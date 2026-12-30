"""OKX single-instrument taker volume in base coin and confirmed candles."""

import asyncio

from backend.cvd.bars import number, okx_bar
from backend.cvd.contracts import BAR_MS, instrument_id
from backend.cvd.sources.http import PublicHTTP, SourceError, aligned_rows

BASE = "https://www.okx.com"


class Okx(PublicHTTP):
    rate_interval = 0.4

    def __init__(self, settings):
        super().__init__(settings, BASE)

    def throttle_code(self, document):
        if isinstance(document, dict) and document.get("code") == '50011':
            return '50011'
        return None

    async def data(self, path, params):
        result = await self.get(path, params)
        if not isinstance(result, dict) or result.get("code") != "0" or not isinstance(result.get("data"), list):
            raise SourceError("OKX 接口业务失败")
        return result["data"]

    async def catalog(self, assets):
        rows = await self.data("/api/v5/public/instruments", {"instType": "SWAP"})
        instruments = {item.get("instId"): item for item in rows}
        result = {}
        for asset in assets:
            instrument = instruments.get(instrument_id(asset, "okx"), {})
            identity = {"instType": "SWAP", "ctType": "linear", "settleCcy": "USDT",
                        "state": "live", "ctValCcy": asset}
            try:
                result[asset] = (all(instrument.get(key) == value for key, value in identity.items())
                                 and number(instrument["ctVal"]) > 0 and number(instrument["ctMult"]) > 0)
            except (KeyError, ValueError):
                result[asset] = False
        return result

    async def bars(self, asset, start, end, historical=False):
        symbol = instrument_id(asset, "okx")
        taker, candles = await asyncio.gather(
            self.data("/api/v5/rubik/stat/taker-volume-contract", {
                "instId": symbol, "period": "15m", "unit": "0",
                "begin": start - BAR_MS, "end": end, "limit": 100,
            }),
            self.data("/api/v5/market/history-candles" if historical else "/api/v5/market/candles", {
                "instId": symbol, "bar": "15m", "before": start - BAR_MS, "after": end, "limit": 100,
            }),
            return_exceptions=True,
        )
        for result in (taker, candles):
            if isinstance(result, BaseException):
                raise result
        volumes, conflicts = aligned_rows(candles, start, end, lambda row: number(row[6]) if row[8] == "1" else None)
        available = [row for row in taker if isinstance(row, list) and len(row) >= 3]
        quantities, taker_conflicts = aligned_rows(available, start, end,
            lambda row: okx_bar(asset, row, volumes[int(row[0])]) if int(row[0]) in volumes else None)
        return quantities, conflicts | taker_conflicts
