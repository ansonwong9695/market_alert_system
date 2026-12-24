import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from backend.main import Runtime, _runtime_rule
from backend.settings import Settings
from backend.storage import utc_now
from backend.rules import Tick
from decimal import Decimal


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        with patch.dict(os.environ, {}, clear=True):
            self.runtime = Runtime(Settings(_env_file=None, database_path=self.path))
        await self.runtime.db.initialize()
        async with self.runtime.db.connection() as db:
            await db.execute(
                "INSERT INTO markets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("m1", "BTC", "BTCUSDT", "binance", "usdt_perpetual", "last_trade", "supported", "0.1", None),
            )
            await db.commit()
        self.rule = {
            "id": "r1", "version": 1, "name": "BTC up", "market_id": "m1",
            "type": "price_level", "parameters": {"direction": "up", "target_price": "100"},
            "delivery_mode": "normal", "lifecycle": "active",
            "created_at": utc_now(), "updated_at": utc_now(),
        }
        await self.runtime.db.save_rule(self.rule)
        self.runtime.rules["r1"] = self.rule
        self.runtime.engines["r1"] = _runtime_rule(self.rule)

    async def asyncTearDown(self):
        await self.runtime.notifications.close()
        for suffix in ("", "-shm", "-wal"):
            try:
                os.remove(self.path + suffix)
            except FileNotFoundError:
                pass

    async def test_market_tick_crossing_atomically_creates_event_and_job(self):
        await self.runtime.on_tick("m1", Tick("trade-1", Decimal("99"), 1_000))
        await self.runtime.on_tick("m1", Tick("trade-2", Decimal("100"), 2_000))
        self.assertEqual(await self.runtime.db.event_count(), 1)
        self.assertEqual(len(await self.runtime.db.pending_jobs()), 1)
        self.assertEqual(self.runtime.rules["r1"]["lifecycle"], "completed")
        event = await self.runtime.db.get_event((await self.runtime.db.pending_jobs())[0]["id"])
        self.assertEqual(json.loads(event["evidence"])["direction"], "up")

    async def test_disconnect_resets_price_baseline_before_reconnect(self):
        await self.runtime.on_tick("m1", Tick("before-gap", Decimal("99"), 1_000))
        await self.runtime.on_disconnect("m1")
        await self.runtime.on_tick("m1", Tick("first-after-gap", Decimal("101"), 10_000))
        await self.runtime.on_tick("m1", Tick("next-after-gap", Decimal("102"), 11_000))
        self.assertEqual(await self.runtime.db.event_count(), 0)
        await self.runtime.on_tick("m1", Tick("return", Decimal("99"), 12_000))
        await self.runtime.on_tick("m1", Tick("cross-after-return", Decimal("100"), 13_000))
        self.assertEqual(await self.runtime.db.event_count(), 1)

    async def test_repeating_price_rule_creates_multiple_events_and_stays_active(self):
        self.rule["parameters"]["repeat"] = True
        await self.runtime.db.save_rule(self.rule, expected_version=1)
        for trade_id, price, timestamp in (
            ("baseline", "99", 1_000),
            ("first-cross", "100", 2_000),
            ("above", "101", 3_000),
            ("return", "99", 4_000),
            ("second-cross", "100", 5_000),
        ):
            await self.runtime.on_tick("m1", Tick(trade_id, Decimal(price), timestamp))
        self.assertEqual(await self.runtime.db.event_count(), 2)
        self.assertEqual(self.runtime.rules["r1"]["lifecycle"], "active")
        self.assertIn("r1", self.runtime.engines)

    async def test_any_direction_rule_triggers_from_either_side(self):
        self.rule["parameters"]["direction"] = "any"
        await self.runtime.db.save_rule(self.rule, expected_version=1)
        self.runtime.rules["r1"] = self.rule
        self.runtime.engines["r1"] = _runtime_rule(self.rule)
        await self.runtime.on_tick("m1", Tick("baseline", Decimal("101"), 1_000))
        await self.runtime.on_tick("m1", Tick("touch", Decimal("99"), 2_000))
        self.assertEqual(await self.runtime.db.event_count(), 1)
        event = await self.runtime.db.get_event((await self.runtime.db.pending_jobs())[0]["id"])
        self.assertEqual(json.loads(event["evidence"])["direction"], "any")

    async def test_price_move_stays_active_and_enqueues_a_new_event_after_cooldown(self):
        move = {
            **self.rule, "id": "move", "type": "price_move",
            "parameters": {"window_seconds": 60, "up_pct": "5", "down_pct": "5", "cooldown_seconds": 60},
        }
        await self.runtime.db.save_rule(move)
        self.runtime.rules = {"move": move}
        engine = _runtime_rule(move)
        self.runtime.engines = {"move": engine}

        for second in range(100, 160):
            await self.runtime.on_tick("m1", Tick(str(second), Decimal("100"), second * 1000))
        await self.runtime.on_tick("m1", Tick("first-up", Decimal("110"), 160_000))
        self.assertEqual((await self.runtime.db.get_rule("move"))["lifecycle"], "active")
        self.assertIs(self.runtime.engines["move"], engine)
        self.assertTrue(self.runtime.notifications.wake.is_set())

        await self.runtime.on_tick("m1", Tick("first-down", Decimal("98"), 161_000))
        await self.runtime.on_tick("m1", Tick("suppressed-up", Decimal("110"), 162_000))
        self.assertEqual(await self.runtime.db.event_count(), 2)
        for second in range(163, 221):
            await self.runtime.on_tick("m1", Tick(str(second), Decimal("100"), second * 1000))
        self.assertEqual(await self.runtime.db.event_count(), 2)

        await self.runtime.on_tick("m1", Tick("second-up", Decimal("106"), 221_000))
        jobs = await self.runtime.db.pending_jobs()
        evidence = [json.loads(job["evidence"]) for job in jobs]
        directions = {item["current"]["trade_id"]: item["direction"] for item in evidence}
        self.assertEqual(directions, {"first-up": "up", "first-down": "down", "second-up": "up"})
        self.assertEqual(self.runtime.rules["move"]["lifecycle"], "active")

    async def test_start_loads_all_active_rules_past_the_api_page_limit(self):
        for index in range(21):
            await self.runtime.db.save_rule({**self.rule, "id": f"active-{index}"})
        await self.runtime.db.save_rule({**self.rule, "id": "paused", "lifecycle": "paused"})
        self.runtime.rules.clear()
        self.runtime.engines.clear()
        with (
            patch.object(self.runtime.market_data, "run", new_callable=AsyncMock),
            patch.object(self.runtime.notifications, "run", new_callable=AsyncMock),
            patch.object(self.runtime, "refresh_health_status", new_callable=AsyncMock),
        ):
            await self.runtime.start()
            try:
                self.assertEqual(len(self.runtime.engines), 22)
                self.assertNotIn("paused", self.runtime.engines)
            finally:
                await self.runtime.stop()


if __name__ == "__main__":
    unittest.main()
