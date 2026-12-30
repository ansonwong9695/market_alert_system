from unittest import IsolatedAsyncioTestCase

import httpx

from backend.cvd.contracts import BAR_MS
from backend.cvd.sources.binance import Binance
from backend.cvd.sources.bybit import Bybit
from backend.cvd.sources.http import SourceError
from backend.cvd.sources.okx import Okx
from backend.settings import Settings


class ExchangeTests(IsolatedAsyncioTestCase):
    async def fake_client(self, factory, handler):
        adapter = factory(Settings(_env_file=None))
        await adapter.client.aclose()
        adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter.rate_interval = 0
        self.addAsyncCleanup(adapter.client.aclose)
        return adapter

    async def test_binance_grid_and_conflicting_duplicates(self):
        candle = lambda start, buy: [start, "5", "6", "4", "5", "12", start + BAR_MS - 1, "600", 18, buy]

        def handler(request):
            self.assertEqual(request.url.path, "/fapi/v1/klines")
            self.assertEqual(request.url.params["endTime"], str(3 * BAR_MS - 1))
            return httpx.Response(200, json=[
                candle(2 * BAR_MS, "9"), candle(BAR_MS, "4"), candle(0, "6"),
                candle(0, "5"), candle(2 * BAR_MS, "9"), candle(3 * BAR_MS, "10"),
            ])

        adapter = await self.fake_client(Binance, handler)
        rows, conflicts = await adapter.bars("BTC", 0, 3 * BAR_MS)
        self.assertEqual(set(rows), {BAR_MS, 2 * BAR_MS})
        self.assertEqual(conflicts, {0})
        self.assertEqual(rows[2 * BAR_MS].delta, 6)

    async def test_okx_only_coin_and_confirmed_quantity_fields(self):
        def handler(request):
            params = request.url.params
            if request.url.path.endswith("taker-volume-contract"):
                self.assertEqual((params["instId"], params["unit"], params["period"]), ("BTC-USDT-SWAP", "0", "15m"))
                self.assertEqual((params["begin"], params["end"], params["limit"]), ("0", str(3 * BAR_MS), "100"))
                return httpx.Response(200, json={"code": "0", "data": [[BAR_MS, "2", "8"], [2 * BAR_MS, "7", "3"]]})
            self.assertTrue(request.url.path.endswith("history-candles"))
            return httpx.Response(200, json={"code": "0", "data": [
                [BAR_MS, "4", "5", "3", "4", "1000", "10", "10000", "1"],
                [2 * BAR_MS, "4", "5", "3", "4", "1000", "10", "10000", "0"],
            ]})

        adapter = await self.fake_client(Okx, handler)
        rows, conflicts = await adapter.bars("BTC", BAR_MS, 3 * BAR_MS, historical=True)
        self.assertEqual(list(rows), [BAR_MS])
        self.assertEqual(rows[BAR_MS].delta, 6)
        self.assertFalse(conflicts)

    async def test_bybit_recent_checks_symbol_and_quantities(self):
        def handler(request):
            self.assertEqual(request.url.params["category"], "linear")
            self.assertEqual(request.url.params["limit"], "1000")
            return httpx.Response(200, json={"retCode": 0, "result": {"list": [
                {"execId": "trade", "time": "449", "symbol": "BTCUSDT", "side": "Sell",
                 "price": "200", "size": "0.5", "isBlockTrade": False},
            ]}})
        adapter = await self.fake_client(Bybit, handler)
        trade = (await adapter.recent("BTC"))[0]
        self.assertEqual((trade.side, trade.ms, trade.size), ("Sell", 449, 0.5))
        with self.assertRaises(SourceError):
            await adapter.recent("ETH")

    async def test_429_honors_retry_after_without_returning_error_payload(self):
        adapter = await self.fake_client(Binance, lambda _: httpx.Response(429, headers={"Retry-After": "25"}))
        with self.assertRaisesRegex(SourceError, "HTTP 429"):
            await adapter.catalog(["BTC"])
        self.assertGreater(adapter.next_start, 0)
