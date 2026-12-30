"""Binance USDⓈ-M perpetual metadata, price candles and base-coin taker volume."""

from backend.cvd.bars import binance_bar
from backend.cvd.contracts import BAR_MS, instrument_id
from backend.cvd.sources.http import PublicHTTP, SourceError, aligned_rows

BASE = "https://fapi.binance.com"


class Binance(PublicHTTP):
    def __init__(self, settings):
        super().__init__(settings, BASE)

    async def catalog(self, assets):
        document = await self.get("/fapi/v1/exchangeInfo")
        if not isinstance(document, dict) or not isinstance(document.get("symbols"), list):
            raise SourceError("Binance 合约目录格式错误")
        symbols = {item.get("symbol"): item for item in document["symbols"]}
        return {
            asset: all(symbols.get(instrument_id(asset, "binance"), {}).get(key) == value
                       for key, value in {"baseAsset": asset, "quoteAsset": "USDT", "marginAsset": "USDT",
                                          "contractType": "PERPETUAL", "status": "TRADING"}.items())
            for asset in assets
        }

    async def bars(self, asset, start, end):
        rows = await self.get("/fapi/v1/klines", {
            "symbol": instrument_id(asset, "binance"), "interval": "15m",
            "startTime": start, "endTime": end - 1, "limit": (end - start) // BAR_MS,
        })
        if not isinstance(rows, list):
            raise SourceError("Binance K 线格式错误")
        return aligned_rows(rows, start, end, lambda row: binance_bar(asset, row))
