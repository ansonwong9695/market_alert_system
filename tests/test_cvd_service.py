import json
from dataclasses import replace
from decimal import Decimal
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from backend.cvd.bars import ZERO
from backend.cvd.collector import CvdCollector
from backend.cvd.contracts import BAR_MS
from backend.cvd.sources.stream import BybitBuffer
from backend.main import Runtime
from backend.settings import Settings
from test_cvd_bars import fixture


class CvdServiceTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = Runtime(Settings(_env_file=None, database_path=folder.name + "/db.sqlite",
                                        cvd_mode="live"))
        self.addAsyncCleanup(self.runtime.notifications.close)
        await self.runtime.db.initialize()
        self.service = self.runtime.cvd
        self.now = 8 * BAR_MS + 10_000
        self.service.clock = lambda: self.now
        self.service.live_after = 0
        self.service.catalog["BTC"] = {"binance": None, "okx": None, "bybit": None}
        market = self.runtime.market_data.markets["binance:usdm:BTCUSDT"]
        await self.runtime.db.save_market(market)
        self.rule = dict(id="cvd", name="test", market_id=market["id"], type="cvd_divergence",
                         version=1, delivery_mode="normal", lifecycle="active",
                         parameters=dict(interval="15m", direction="bottom",
                                         coverage_id="bn_okx_bybit_usdt_perp_coin_v1"),
                         created_at="1970-01-01T00:00:00.000Z", updated_at="1970-01-01T00:00:00.000Z")
        await self.runtime.db.save_rule(self.rule)
        self.service.sync_rule(self.rule)

    async def test_complete_live_boundary_and_replay(self):
        await self.service.store.save_bars(fixture(), self.now)
        end = 8 * BAR_MS
        self.assertTrue(await self.service.evaluate("BTC", end))
        self.assertTrue(await self.service.evaluate("BTC", end))
        self.assertEqual(await self.runtime.db.event_count(), 1)
        self.assertTrue(self.runtime.notifications.wake.is_set())
        status = self.service.status("BTC", "15m", self.now)
        self.assertEqual((status["status"], status["continuous_bars"]), ("monitoring", 8))

    async def test_expired_and_replay_boundaries_do_not_send(self):
        end = 8 * BAR_MS
        await self.service.store.save_bars(fixture(), self.now)
        self.service.live_after = end
        self.assertTrue(await self.service.evaluate("BTC", end))
        self.assertEqual(await self.runtime.db.event_count(), 0)
        await self.service.store.save_bars(fixture(), self.now)
        self.service.live_after = 0
        self.now = end + 120_001
        await self.service.evaluate("BTC", end)
        self.assertEqual(await self.runtime.db.event_count(), 0)

    async def test_missing_source_waits_then_blocks_and_does_not_backfill(self):
        end = 8 * BAR_MS
        rows = fixture()
        await self.service.store.save_bars(rows[:-1], self.now)
        self.assertFalse(await self.service.evaluate("BTC", end))
        self.assertNotEqual(self.service.status("BTC", "15m", self.now)["status"], "data_unavailable")
        self.now = end + 30_001
        self.assertEqual(self.service.status("BTC", "15m", self.now)["status"], "data_unavailable")
        self.now = end + 120_001
        await self.service.evaluate("BTC", end)
        await self.service.store.save_bars(rows[-1:], self.now)
        await self.service.evaluate("BTC", end, replay=True)
        self.assertEqual(await self.runtime.db.event_count(), 0)

    async def test_two_round_verification_then_stable_archive_replacement(self):
        rows = fixture()
        start, end = 7 * BAR_MS, 8 * BAR_MS
        binance, okx, bybit = AsyncMock(), AsyncMock(), AsyncMock()
        binance.bars.return_value = ({start: rows[-3]}, set())
        okx.bars.return_value = ({start: rows[-2]}, set())
        bybit.totals.return_value = ({start: ZERO}, set())
        collector = CvdCollector(self.service.store, binance, okx, bybit, {"BTC": BybitBuffer()}, self.service.clock)
        archive = {start: (ZERO, ZERO)}
        await collector.poll("BTC", start, end, archive=archive)
        self.now += 1
        self.assertFalse(any(row.quality == "verified" for row in await self.service.store.bars("BTC", start, end)))
        await collector.poll("BTC", start, end, archive=archive)
        self.now += 1
        stored = await self.service.store.bars("BTC", start, end)
        self.assertEqual([row.quality for row in stored], ["verified"] * 3)
        self.assertEqual(stored[-1].method, "archive")
        await collector.poll("BTC", start, end, archive=archive)
        self.now += 1
        self.assertEqual(await self.service.store.bars("BTC", start, end), stored)

    async def test_revision_retracts_only_uncommitted_signal_and_event_snapshot_remains(self):
        end = 8 * BAR_MS
        await self.service.store.save_bars(fixture(), self.now)
        await self.service.evaluate("BTC", end)
        event = (await self.runtime.db.list_events())[0]
        detail = await self.runtime.db.get_event(event["id"])
        evidence = json.loads(detail["evidence"])
        self.assertFalse(await self.service.store.data_revised(evidence))
        original = (await self.service.store.bars("BTC", 0, BAR_MS))[0]
        await self.service.store.save_bars([replace(original, quality="pending", buy=ZERO + 1)], self.now)
        self.assertFalse(await self.service.store.data_revised(evidence))
        await self.service.store.save_bars([replace(original, buy=ZERO + 1)], self.now)
        self.assertTrue(await self.service.store.data_revised(evidence))
        self.assertEqual((await self.runtime.db.get_event(event["id"]))["evidence"], detail["evidence"])

    async def test_observe_mode_and_new_live_effective_line(self):
        self.service.settings = self.service.settings.model_copy(update={"cvd_mode": "observe"})
        await self.service.store.save_bars(fixture(), self.now)
        await self.service.evaluate("BTC", 8 * BAR_MS)
        self.assertEqual(await self.runtime.db.event_count(), 0)
        state = await self.service.store.rule_state(self.rule["id"])
        self.assertEqual(state["skip_reason"], "observe")
        self.service.settings = self.service.settings.model_copy(update={"cvd_mode": "live"})
        self.service.live_after = self.now
        await self.service.evaluate("BTC", 8 * BAR_MS)
        self.assertEqual(await self.runtime.db.event_count(), 0)

    async def test_both_directions_at_deadline_and_price_engine_isolation(self):
        self.service.directions = ("bottom", "top", "both")
        end = 10 * BAR_MS
        self.now = end + 120_000
        updated = {**self.rule, "version": 2,
                   "parameters": {**self.rule["parameters"], "direction": "both"}}
        await self.runtime.db.save_rule(updated, expected_version=1)
        self.service.sync_rule(updated)
        lows = [100] * 10
        highs = [110] * 10
        net = [0] * 10
        lows[2], lows[7], highs[3], highs[7], net[3], net[7] = 90, 80, 120, 130, 20, -5
        rows = [
            replace(row, ohlc=tuple(map(Decimal, (105, highs[i // 3], lows[i // 3], 105))))
            if row.venue == "binance" else row
            for i, row in enumerate(fixture(lows, net))
        ]
        await self.service.store.save_bars(rows, self.now)
        await self.service.evaluate("BTC", end)
        jobs = await self.runtime.db.pending_jobs()
        self.assertEqual({json.loads(row["evidence"])["direction"] for row in jobs}, {"bottom", "top"})
        self.assertNotIn(updated["id"], self.runtime.engines)
