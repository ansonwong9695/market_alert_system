"""Closed-bar pivot confirmation and immutable evidence assembly."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256

from backend.cvd.bars import Bar, ZERO, contiguous_suffix, text
from backend.cvd.contracts import ALGORITHM, COVERAGE, HISTORY_BARS, VENUES, instrument_id


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def timestamp(ms: int) -> str:
    return (EPOCH + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def revision_key(rows) -> str:
    keys = "\n".join(f"{r.coverage}|{r.asset}|{r.open_ms}|{r.venue}|{r.instrument}|{r.revision}"
                     for r in rows)
    return sha256(keys.encode()).hexdigest()


def is_divergence(side: str, a: Decimal, b: Decimal, delta: Decimal) -> bool:
    return b < a and delta > 0 if side == "bottom" else b > a and delta < 0


@dataclass(frozen=True)
class Signal:
    side: str
    a: int
    b: int
    bars: tuple[Bar, ...]

    def evidence(self, asset, interval, verified_ms):
        field = 2 if self.side == "bottom" else 1
        with localcontext() as ctx:
            ctx.prec = 50
            cvd = ZERO
            chart = []
            for bar in self.bars:
                cvd += bar.delta
                chart.append({"close_at": timestamp(bar.end_ms), "high": text(bar.ohlc[1]),
                              "low": text(bar.ohlc[2]), "cvd_qty": text(cvd)})
            delta = Decimal(chart[self.b]["cvd_qty"]) - Decimal(chart[self.a]["cvd_qty"])
            contributions = [
                {"venue": venue, "instrument_id": instrument_id(asset, venue),
                 "delta_qty": text(sum((bar.source_deltas[index] for bar in self.bars[self.a + 1:self.b + 1]), ZERO))}
                for index, venue in enumerate(VENUES)
            ]
        a, b = (
            {"close_at": chart[index]["close_at"], "price": text(self.bars[index].ohlc[field]),
             "cvd_qty": chart[index]["cvd_qty"]}
            for index in (self.a, self.b)
        )
        return {
            "kind": "cvd_divergence", "algorithm": ALGORITHM, "interval": interval, "direction": self.side,
            "coverage_id": COVERAGE, "asset": asset, "unit": "coin", "a": a, "b": b,
            "distance_bars": self.b - self.a, "confirmed_at": chart[-1]["close_at"],
            "verified_at": timestamp(verified_ms), "baseline_at": timestamp(self.bars[0].open_ms),
            "delta_qty": text(delta), "contributions": contributions, "bars": chart,
            "revision_key": revision_key(row for bar in self.bars for row in bar.rows),
        }


def examine(bars: list[Bar]):
    """Evaluate only the newest confirmation boundary and in-progress candidates."""
    bars = contiguous_suffix(bars)[-HISTORY_BARS:]
    candidates, signals = [], []
    for side, field, sign in (("bottom", 2, -1), ("top", 1, 1)):
        prices = [bar.ohlc[field] for bar in bars]

        def is_pivot(index, right):
            neighbors = prices[index - 2:index] + prices[index + 1:index + 1 + right]
            return all((prices[index] > other if sign == 1 else prices[index] < other) for other in neighbors)

        for right in (2, 1, 0):
            b = len(bars) - 1 - right
            if b < 5 or not is_pivot(b, right):
                continue
            a = next((i for i in range(b - 3, max(2, b - 30) - 1, -1) if is_pivot(i, 2)), None)
            if a is None:
                continue
            with localcontext() as ctx:
                ctx.prec = 50
                delta = sum((bar.delta for bar in bars[a + 1:b + 1]), ZERO)
            if not is_divergence(side, prices[a], prices[b], delta):
                continue
            if right == 2:
                signals.append(Signal(side, 2, b - a + 2, tuple(bars[a - 2:])))
            else:
                candidates.append({
                    "direction": side, "a_close_at": timestamp(bars[a].end_ms),
                    "b_close_at": timestamp(bars[b].end_ms), "right_bars": right,
                    "expected_confirmation_at": timestamp(bars[b].end_ms + 2 * (bars[b].end_ms - bars[b].open_ms)),
                })
    return candidates, signals
