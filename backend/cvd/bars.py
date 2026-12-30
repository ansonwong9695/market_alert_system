"""Normalize and validate 15-minute source rows, then compose UTC bars."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import Iterable

from backend.cvd.contracts import BAR_MS, COVERAGE, VENUES, instrument_id

EPSILON = Decimal("0.0000001")
ZERO = Decimal(0)


def number(value) -> Decimal:
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise ValueError("expected a decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc
    if (not result.is_finite() or result < 0 or result.adjusted() >= 20
            or result.as_tuple().exponent < -18):
        raise ValueError("quantity or price out of bounds")
    return result


def integer(value) -> int:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("expected an integer")
    return int(value)


def open_time(value) -> int:
    result = integer(value)
    if result < 0 or result % BAR_MS:
        raise ValueError("invalid 15m grid")
    return result


def text(value: Decimal) -> str:
    return format(value, "f")


@dataclass(frozen=True)
class SourceBar:
    asset: str
    open_ms: int
    venue: str
    instrument: str
    buy: Decimal | None = None
    sell: Decimal | None = None
    total: Decimal | None = None
    method: str | None = None
    quality: str = "pending"
    reason: str | None = None
    ohlc: tuple[Decimal, Decimal, Decimal, Decimal] | None = None
    revision: int = 0
    coverage: str = COVERAGE

    @property
    def delta(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 50
            return self.buy - self.sell

    @property
    def values(self):
        return self.buy, self.sell, self.total, self.ohlc


def binance_bar(asset: str, row: list) -> SourceBar:
    start = open_time(row[0])
    if integer(row[6]) != start + BAR_MS - 1:
        raise ValueError("unexpected Binance close time")
    op, high, low, close = (number(value) for value in row[1:5])
    if not (0 < low <= min(op, close) <= max(op, close) <= high):
        raise ValueError("invalid OHLC")
    total, buy = number(row[5]), number(row[9])
    if buy > total:
        raise ValueError("Binance taker buy quantity exceeds total")
    with localcontext() as ctx:
        ctx.prec = 50
        sell = total - buy
    return SourceBar(asset, start, "binance", instrument_id(asset, "binance"), buy, sell,
                     total, "rest", ohlc=(op, high, low, close))


def checked_bar(asset, start, venue, buy, sell, total, method):
    with localcontext() as ctx:
        ctx.prec = 50
        difference = abs(buy + sell - total)
    # Bybit's independently aggregated linear quantities must reconcile exactly.
    epsilon = EPSILON if venue == "okx" else ZERO
    passed = difference <= epsilon
    return SourceBar(asset, start, venue, instrument_id(asset, venue), buy, sell, total, method,
                     "pending" if passed else "disputed",
                     None if passed else f"主动买卖量与同所 K 线总量差 {text(difference)} {asset}")


def okx_bar(asset: str, row: list, total: Decimal) -> SourceBar:
    return checked_bar(asset, open_time(row[0]), "okx", number(row[2]), number(row[1]), total, "rest")


@dataclass(frozen=True)
class Bar:
    open_ms: int
    end_ms: int
    ohlc: tuple[Decimal, Decimal, Decimal, Decimal]
    source_deltas: tuple[Decimal, Decimal, Decimal]
    rows: tuple[SourceBar, ...]

    @property
    def delta(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 50
            return sum(self.source_deltas, ZERO)


def aggregate(asset: str, units: int, rows: Iterable[SourceBar]) -> list[Bar]:
    size = units * BAR_MS
    groups: dict[int, list[SourceBar]] = defaultdict(list)
    for row in rows:
        groups[row.open_ms // size * size].append(row)
    result = []
    for start, group in sorted(groups.items()):
        expected = [(ms, venue) for ms in range(start, start + size, BAR_MS) for venue in VENUES]
        mapped = {(row.open_ms, row.venue): row for row in group}
        if len(mapped) != len(group) or mapped.keys() != set(expected):
            continue
        ordered = tuple(mapped[key] for key in expected)
        if any(row.quality != "verified" or row.coverage != COVERAGE or row.asset != asset
               or row.instrument != instrument_id(asset, row.venue)
               or any(value is None or not value.is_finite() or value < 0 for value in (row.buy, row.sell, row.total))
               for row in ordered):
            continue
        prices = [row.ohlc for row in ordered[::3]]
        if any(price is None for price in prices):
            continue
        ohlc = (prices[0][0], max(price[1] for price in prices),
                min(price[2] for price in prices), prices[-1][3])
        with localcontext() as ctx:
            ctx.prec = 50
            deltas = tuple(sum((row.delta for row in ordered[index::3]), ZERO) for index in range(3))
        result.append(Bar(start, start + size, ohlc, deltas, ordered))
    return result


def contiguous_suffix(bars: list[Bar]) -> list[Bar]:
    start = len(bars) - 1
    while start > 0 and bars[start - 1].end_ms == bars[start].open_ms:
        start -= 1
    return bars[max(0, start):]
