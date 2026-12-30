from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from backend.cvd.contracts import BAR_MS, COVERAGE
from backend.cvd.store import CvdStore
from backend.storage import Database
from test_cvd_bars import fixture


class CvdStoreTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(folder.name + "/alerts.db")
        await self.db.initialize()
        self.store = CvdStore(self.db)
        self.market = "binance:usdm:BTCUSDT"
        await self.db.save_market(dict(id=self.market, coin="BTC", symbol="BTCUSDT", exchange="binance",
                                      contract_type="usdt_perpetual", price_type="last_trade",
                                      availability="supported", tick_size="0.1", reason=None))
        self.rule = dict(id="cvd-rule", type="cvd_divergence", market_id=self.market, version=1,
                         parameters=dict(interval="15m", coverage_id=COVERAGE, direction="both"),
                         delivery_mode="normal", name="test", lifecycle="active",
                         created_at="1970-01-01T00:00:00.000Z", updated_at="1970-01-01T00:00:00.000Z")
        await self.db.save_rule(self.rule)

    async def test_revisions_and_atomic_boundaries(self):
        await self.store.save_bars(fixture(), 8 * BAR_MS)
        rows = await self.store.bars("BTC", 0, 8 * BAR_MS)
        self.assertTrue(all(row.revision == 1 for row in rows))
        await self.store.save_bars(fixture(), 8 * BAR_MS + 100)
        self.assertEqual(rows, await self.store.bars("BTC", 0, 8 * BAR_MS))
        with patch.object(self.db, "insert_trigger", side_effect=RuntimeError("commit interruption")):
            with self.assertRaises(RuntimeError):
                await self.store.commit(self.rule, 8 * BAR_MS, rows, [("evt_test", "title", {}, "key")],
                                        None, lambda: 8 * BAR_MS)
        self.assertEqual(await self.db.event_count(), 0)
        self.assertIsNone((await self.store.rule_state(self.rule["id"]))["last_evaluated_end"])
        self.assertEqual(await self.store.commit(self.rule, 8 * BAR_MS, rows, [("evt_test", "title", {}, "key")],
                                                 None, lambda: 8 * BAR_MS), 1)
        other = CvdStore(Database(self.db.path))
        self.assertEqual(await other.commit(self.rule, 8 * BAR_MS, rows, [("evt_test2", "title", {}, "key")],
                                            None, lambda: 8 * BAR_MS), 0)
        self.assertEqual(await self.db.event_count(), 1)
        self.assertEqual(len(await self.db.pending_jobs()), 1)
        await self.store.save_bars([replace(rows[0], quality="disputed")], 8 * BAR_MS + 1)
        self.assertNotEqual(rows[0], (await self.store.bars("BTC", 0, BAR_MS))[0])

    async def test_pause_wins_and_rename_preserves_effective_line(self):
        renamed = {**self.rule, "name": "renamed", "version": 2,
                   "updated_at": "1970-01-01T00:15:00.000Z"}
        await self.db.save_rule(renamed, expected_version=1)
        self.assertEqual((await self.store.rule_state(self.rule["id"]))["effective_after"], 0)
        await self.db.save_rule({**renamed, "version": 3, "lifecycle": "paused"}, expected_version=2)
        self.assertEqual(await self.store.commit(renamed, 8 * BAR_MS, [], [("evt", "title", {}, "key")],
                                                 None, lambda: 8 * BAR_MS), 0)
        self.assertEqual(await self.db.event_count(), 0)

    async def test_additive_migration_preserves_v1_rules_and_jobs(self):
        from backend.storage import SCHEMA

        old_path = self.db.path + ".old"
        legacy = Database(old_path)
        async with legacy.connection() as db:
            await db.executescript(SCHEMA)
        await legacy.save_market(dict(id=self.market, coin="BTC", symbol="BTCUSDT", exchange="binance",
                                      contract_type="usdt_perpetual", price_type="last_trade",
                                      availability="supported", tick_size="0.1", reason=None))
        original = {**self.rule, "type": "price_level", "parameters": {"direction": "up", "target_price": "123"}}
        await legacy.save_rule(original)
        await legacy.save_test_event("old-test", "normal", "legacy")
        rule_before = dict(await legacy.get_rule(original["id"]))
        job_before = dict(await legacy.get_event("old-test"))

        upgraded = Database(old_path)
        await upgraded.initialize()
        await upgraded.initialize()
        self.assertEqual(dict(await upgraded.get_rule(original["id"])), rule_before)
        self.assertEqual(dict(await upgraded.get_event("old-test")), job_before)
        self.assertEqual(await CvdStore(upgraded).bars("BTC", 0, BAR_MS), [])
        self.assertIsNone(await CvdStore(upgraded).rule_state(original["id"]))
        async with upgraded.connection() as db:
            async with db.execute("PRAGMA journal_mode") as cursor:
                self.assertEqual((await cursor.fetchone())[0], "wal")
