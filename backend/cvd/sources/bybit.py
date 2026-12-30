"""Bybit linear instruments, recent public executions and K-line totals."""

import asyncio
from dataclasses import dataclass
from decimal import Decimal

from backend.cvd.bars import integer, number
from backend.cvd.contracts import BAR_MS, instrument_id
from backend.cvd.sources.http import PublicHTTP, SourceError, aligned_rows

BASE = "https://api.bybit.com"
WS_URL = "wss://stream.bybit.com/v5/public/linear"


@dataclass(frozen=True)
class Execution:
    trade_id: str
    ms: int
    side: str
    price: Decimal
    size: Decimal

    @classmethod
    def parse(cls, trade_id, ms, side, price, size):
        if not isinstance(trade_id, str) or not trade_id or side not in ("Buy", "Sell") or ms < 0:
            raise ValueError("invalid Bybit trade identity, time or side")
        price, size = number(price), number(size)
        if not price or not size:
            raise ValueError("Bybit trade price and size must be positive")
        return cls(trade_id, ms, side, price, size)

    @classmethod
    def from_ws(cls, row):
        return cls.parse(row["i"], integer(row["T"]), row["S"], row["p"], row["v"])

    @classmethod
    def from_rest(cls, row):
        return cls.parse(row["execId"], integer(row["time"]), row["side"], row["price"], row["size"])


class Bybit(PublicHTTP):
    def __init__(self, settings):
        super().__init__(settings, BASE)

    def throttle_code(self, document):
        if isinstance(document, dict) and document.get("retCode") == 10006:
            return 10006
        return None

    async def rows(self, path, params):
        document = await self.get(path, {"category": "linear", **params})
        if not isinstance(document, dict) or document.get("retCode") != 0:
            raise SourceError("Bybit 接口业务失败")
        rows = document.get("result", {}).get("list")
        if not isinstance(rows, list):
            raise SourceError("Bybit 响应格式错误")
        return rows

    async def catalog(self, assets):
        async def check(asset):
            symbol = instrument_id(asset, "bybit")
            rows = await self.rows("/v5/market/instruments-info", {"symbol": symbol})
            fields = {"symbol": symbol, "contractType": "LinearPerpetual", "status": "Trading",
                      "baseCoin": asset, "quoteCoin": "USDT", "settleCoin": "USDT"}
            return any(all(row.get(key) == value for key, value in fields.items()) for row in rows)
        results = await asyncio.gather(*(check(asset) for asset in assets), return_exceptions=True)
        return dict(zip(assets, results))

    async def recent(self, asset):
        symbol = instrument_id(asset, "bybit")
        rows = await self.rows("/v5/market/recent-trade", {"symbol": symbol, "limit": 1000})
        if any(row.get("symbol") != symbol for row in rows):
            raise SourceError("Bybit 近期成交包含不同合约")
        return [Execution.from_rest(row) for row in rows]

    async def totals(self, asset, start, end):
        rows = await self.rows("/v5/market/kline", {
            "symbol": instrument_id(asset, "bybit"), "interval": 15,
            "start": start, "end": end - 1, "limit": (end - start) // BAR_MS,
        })
        return aligned_rows(rows, start, end, lambda row: number(row[5]))
