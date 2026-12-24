import asyncio
import json
import os
import tempfile
import unittest

from backend.storage import Database, utc_now


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.database = Database(self.path)
        await self.database.initialize()
        async with self.database.connection() as db:
            await db.execute(
                "INSERT INTO markets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("m1", "BTC", "BTCUSDT", "binance", "usdt_perpetual", "last_trade", "supported", "0.1", None),
            )
            await db.execute(
                "INSERT INTO rules(id, version, name, market_id, type, parameters, delivery_mode, "
                "lifecycle, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("r1", 1, "BTC up", "m1", "price_level", json.dumps({"direction": "up", "target_price": "100"}),
                 "normal", "active", utc_now(), utc_now()),
            )
            await db.commit()

    async def asyncTearDown(self):
        for suffix in ("", "-shm", "-wal"):
            try:
                os.remove(self.path + suffix)
            except FileNotFoundError:
                pass

    async def test_event_snapshot_job_and_rule_completion_commit_atomically(self):
        rule = {"id": "r1", "version": 1, "name": "BTC up", "market_id": "m1", "type": "price_level",
                "parameters": {"direction": "up", "target_price": "100"}, "delivery_mode": "normal"}
        committed = await self.database.create_trigger_event(
            "evt1", rule, {"kind": "price_level"}, utc_now(), "r1:trade-1:up"
        )
        self.assertTrue(committed)
        self.assertEqual(len(await self.database.pending_jobs()), 1)
        stored_rule = await self.database.get_rule("r1")
        self.assertEqual(stored_rule["lifecycle"], "completed")
        event = await self.database.get_event("evt1")
        self.assertEqual(json.loads(event["rule_snapshot"])["version"], 1)

    async def test_repeating_rule_keeps_active_after_event_commit(self):
        rule = {
            "id": "r1", "version": 1, "name": "BTC up", "market_id": "m1", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100", "repeat": True},
            "delivery_mode": "normal", "lifecycle": "active",
        }
        self.assertTrue(await self.database.create_trigger_event(
            "evt-repeat-1", rule, {"kind": "price_level"}, utc_now(), "r1:trade-1:up",
        ))
        stored_rule = await self.database.get_rule("r1")
        self.assertEqual(stored_rule["lifecycle"], "active")
        self.assertTrue(await self.database.create_trigger_event(
            "evt-repeat-2", rule, {"kind": "price_level"}, utc_now(), "r1:trade-2:up",
        ))
        self.assertEqual(await self.database.event_count(), 2)

    async def test_replayed_price_move_trigger_does_not_enqueue_a_second_job(self):
        row = await self.database.get_rule("r1")
        rule = {
            **dict(row), "id": "move", "type": "price_move",
            "parameters": {"window_seconds": 60, "up_pct": "5"},
        }
        await self.database.save_rule(rule)
        key = "move:trade-1:up"
        self.assertTrue(await self.database.create_trigger_event(
            "evt-original", rule, {"kind": "price_move"}, utc_now(), key,
        ))
        self.assertEqual((await self.database.get_rule("move"))["lifecycle"], "active")
        self.assertFalse(await self.database.create_trigger_event(
            "evt-replayed", rule, {"kind": "price_move"}, utc_now(), key,
        ))
        self.assertEqual([job["id"] for job in await self.database.pending_jobs()], ["evt-original"])

    async def test_initialize_recovers_only_old_completed_price_move_rules(self):
        row = await self.database.get_rule("r1")
        move = {
            **dict(row), "type": "price_move",
            "parameters": {"window_seconds": 60, "up_pct": "5"},
        }
        await self.database.save_rule({**move, "id": "move", "lifecycle": "active"})
        await self.database.create_trigger_event(
            "evt-original", {**move, "id": "move"}, {"kind": "price_move"}, utc_now(), "move:trade-1:up",
        )
        await self.database.save_rule({**move, "id": "paused", "lifecycle": "paused"})
        await self.database.save_rule({**move, "id": "deleted", "lifecycle": "completed"})
        await self.database.delete_rule("deleted", 1)
        async with self.database.connection() as db:
            await db.execute("UPDATE rules SET lifecycle='completed' WHERE id IN ('r1', 'move')")
            await db.commit()
        snapshot = dict(await self.database.get_event("evt-original"))

        await self.database.initialize()
        await self.database.initialize()
        recovered = await self.database.get_rule("move")
        self.assertEqual((recovered["lifecycle"], recovered["version"]), ("active", 2))
        self.assertEqual((await self.database.get_rule("r1"))["lifecycle"], "completed")
        self.assertEqual((await self.database.get_rule("paused"))["lifecycle"], "paused")
        self.assertIsNone(await self.database.get_rule("deleted"))
        self.assertEqual(dict(await self.database.get_event("evt-original")), snapshot)

    async def test_rule_state_conflict_creates_no_event_or_job(self):
        rule = {"id": "r1", "version": 2, "name": "BTC up", "market_id": "m1", "type": "price_level",
                "parameters": {"direction": "up", "target_price": "100"}, "delivery_mode": "normal"}
        committed = await self.database.create_trigger_event(
            "evt1", rule, {"kind": "price_level"}, utc_now(), "r1:trade-1:up"
        )
        self.assertFalse(committed)
        self.assertEqual(await self.database.event_count(), 0)
        self.assertEqual(await self.database.pending_jobs(), [])

    async def test_rule_deleted_before_trigger_cannot_enqueue_event(self):
        row = await self.database.get_rule("r1")
        rule = {**dict(row), "parameters": json.loads(row["parameters"])}
        self.assertEqual(await self.database.delete_rule("r1", 1), "deleted")
        self.assertFalse(await self.database.create_trigger_event(
            "evt1", rule, {"kind": "price_level"}, utc_now(), "r1:trade-1:up"
        ))
        self.assertEqual(await self.database.pending_jobs(), [])

    async def test_delete_completed_rule_preserves_event_and_pending_delivery_across_restart(self):
        row = await self.database.get_rule("r1")
        rule = {**dict(row), "parameters": json.loads(row["parameters"])}
        self.assertTrue(await self.database.create_trigger_event(
            "evt1", rule, {"kind": "price_level"}, utc_now(), "r1:trade-1:up"
        ))
        snapshot = dict(await self.database.get_event("evt1"))
        self.assertEqual(await self.database.delete_rule("r1", 1), "deleted")
        reopened = Database(self.path)
        await reopened.initialize()
        self.assertIsNone(await reopened.get_rule("r1"))
        self.assertEqual(await reopened.list_rules(), [])
        self.assertEqual(dict(await reopened.get_event("evt1")), snapshot)
        self.assertEqual([job["id"] for job in await reopened.pending_jobs()], ["evt1"])
        async with reopened.connection() as db:
            cursor = await db.execute("SELECT deleted_at, version FROM rules WHERE id = 'r1'")
            deleted = await cursor.fetchone()
        self.assertIsNotNone(deleted["deleted_at"])
        self.assertEqual(deleted["version"], 2)

    async def test_initialize_migrates_existing_rules_without_deleted_at(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Database(os.path.join(directory, "legacy.db"))
            async with legacy.connection() as db:
                await db.execute(
                    "CREATE TABLE rules (id TEXT PRIMARY KEY, version INTEGER NOT NULL, name TEXT NOT NULL, "
                    "market_id TEXT NOT NULL, type TEXT NOT NULL, parameters TEXT NOT NULL, "
                    "delivery_mode TEXT NOT NULL, lifecycle TEXT NOT NULL, created_at TEXT NOT NULL, "
                    "updated_at TEXT NOT NULL)"
                )
                now = utc_now()
                await db.execute(
                    "INSERT INTO rules VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("legacy", 3, "BTC up", "m1", "price_level", "{}", "normal", "active", now, now),
                )
                await db.commit()
            await legacy.initialize()
            rule = await legacy.get_rule("legacy")
            self.assertEqual(rule["version"], 3)
            self.assertIsNone(rule["deleted_at"])
            self.assertEqual(await legacy.delete_rule("legacy", 3), "deleted")

    async def test_event_filters_and_pagination_share_the_same_count(self):
        now = utc_now()
        await self.database.save_test_event("evt-a", "normal", "First test")
        await self.database.save_test_event("evt-b", "normal", "Second test")
        filters = {"kind": "notification_test", "delivery_status": "pending"}
        rows = await self.database.list_events(filters, limit=1, offset=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(await self.database.count_events(filters), 2)
        filtered = await self.database.list_events({"from": now}, limit=10)
        self.assertEqual(len(filtered), 2)

    async def test_session_writes_serialize_concurrent_requests(self):
        await asyncio.gather(*(
            self.database.save_session(f"token-{index}", "admin", f"csrf-{index}", utc_now())
            for index in range(12)
        ))
        async with self.database.connection() as db:
            cursor = await db.execute("SELECT count(*) FROM sessions")
            row = await cursor.fetchone()
        self.assertEqual(row[0], 12)


if __name__ == "__main__":
    unittest.main()
