"""SQLite persistence and atomic trigger enqueueing."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional

import aiosqlite

from backend.cvd.store import SCHEMA as CVD_SCHEMA, set_effective_line
from backend.rules import completes_on_trigger


SCHEMA = """
CREATE TABLE IF NOT EXISTS markets (
  id TEXT PRIMARY KEY, coin TEXT NOT NULL, symbol TEXT NOT NULL,
  exchange TEXT NOT NULL, contract_type TEXT NOT NULL, price_type TEXT NOT NULL,
  availability TEXT NOT NULL, tick_size TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS rules (
  id TEXT PRIMARY KEY, version INTEGER NOT NULL, name TEXT NOT NULL,
  market_id TEXT NOT NULL REFERENCES markets(id), type TEXT NOT NULL,
  parameters TEXT NOT NULL, delivery_mode TEXT NOT NULL,
  lifecycle TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, rule_id TEXT, market_id TEXT,
  title TEXT NOT NULL, occurred_at TEXT NOT NULL, created_at TEXT NOT NULL,
  rule_snapshot TEXT, evidence TEXT, dedupe_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS notification_jobs (
  event_id TEXT PRIMARY KEY REFERENCES events(id), mode TEXT NOT NULL,
  status TEXT NOT NULL, attempt_count INTEGER NOT NULL DEFAULT 0,
  final_channel TEXT, fallback_triggered INTEGER NOT NULL DEFAULT 0,
  last_attempt_at TEXT, accepted_at TEXT, error_code TEXT,
  next_attempt_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, username TEXT NOT NULL, csrf_token TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_pending ON notification_jobs(status, next_attempt_at);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self.write_lock = asyncio.Lock()

    async def connect(self) -> aiosqlite.Connection:
        db = await aiosqlite.connect(self.path, timeout=5)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA synchronous=NORMAL")
        await db.execute("PRAGMA busy_timeout=5000")
        await db.execute("PRAGMA foreign_keys=ON")
        return db

    @asynccontextmanager
    async def connection(self):
        db = await self.connect()
        try:
            yield db
        finally:
            await db.close()

    async def initialize(self) -> None:
        async with self.connection() as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.executescript(SCHEMA + CVD_SCHEMA)
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute("PRAGMA table_info(rules)") as cursor:
                columns = await cursor.fetchall()
            if not any(column["name"] == "deleted_at" for column in columns):
                await db.execute("ALTER TABLE rules ADD COLUMN deleted_at TEXT")
            # Older versions incorrectly completed price-move rules after their first event.
            await db.execute(
                "UPDATE rules SET lifecycle='active', version=version+1, updated_at=? "
                "WHERE type='price_move' AND lifecycle='completed' AND deleted_at IS NULL",
                (utc_now(),),
            )
            await db.commit()

    async def create_trigger_event(
        self,
        event_id: str,
        rule: Dict[str, Any],
        evidence: Dict[str, Any],
        occurred_at: str,
        dedupe_key: str,
    ) -> bool:
        now = utc_now()
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute("BEGIN IMMEDIATE")
                cursor = await db.execute(
                    "SELECT lifecycle, version FROM rules WHERE id=? AND deleted_at IS NULL", (rule["id"],)
                )
                current = await cursor.fetchone()
                if current is None or current["lifecycle"] != "active" or current["version"] != rule["version"]:
                    await db.rollback()
                    return False
                if not await self.insert_trigger(db, event_id, rule, evidence, occurred_at, dedupe_key, now):
                    await db.rollback()
                    return False
                lifecycle = "completed" if completes_on_trigger(rule["type"], rule["parameters"]) else "active"
                await db.execute(
                    "UPDATE rules SET lifecycle=?, updated_at=? WHERE id=?", (lifecycle, now, rule["id"]),
                )
                await db.commit()
                return True

    async def insert_trigger(self, db, event_id, rule, evidence, occurred_at, dedupe_key, now, *, title=None):
        snapshot = {key: rule[key] for key in (
            "id", "version", "name", "market_id", "type", "parameters", "delivery_mode",
        )}
        cursor = await db.execute(
            "INSERT INTO events VALUES (?, 'market_trigger', ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(dedupe_key) DO NOTHING",
            (event_id, rule["id"], rule["market_id"], title or rule["name"], occurred_at,
             now, json.dumps(snapshot), json.dumps(evidence), dedupe_key),
        )
        if cursor.rowcount != 1:
            return False
        await db.execute(
            "INSERT INTO notification_jobs(event_id, mode, status, created_at) VALUES (?, ?, 'pending', ?)",
            (event_id, rule["delivery_mode"], now),
        )
        return True

    async def pending_jobs(self, due: Optional[str] = None, limit: int = -1) -> list[aiosqlite.Row]:
        async with self.connection() as db:
            cursor = await db.execute(
                "SELECT e.*, j.mode, j.status, j.attempt_count, j.fallback_triggered, j.next_attempt_at "
                "FROM notification_jobs j JOIN events e ON e.id=j.event_id "
                "WHERE j.status IN ('pending','sending') AND "
                "(? IS NULL OR j.next_attempt_at IS NULL OR j.next_attempt_at<=?) "
                "ORDER BY e.created_at, e.id LIMIT ?",
                (due, due, limit),
            )
            return await cursor.fetchall()

    async def next_job_due(self) -> Optional[str]:
        async with self.connection() as db:
            async with db.execute(
                "SELECT min(next_attempt_at) FROM notification_jobs WHERE status IN ('pending','sending')"
            ) as cursor:
                return (await cursor.fetchone())[0]

    async def list_rules(self, filters: Optional[Dict[str, str]] = None, limit: int = 20, offset: int = 0) -> list[aiosqlite.Row]:
        filters = filters or {}
        conditions = ["deleted_at IS NULL"]
        values = []
        for key in ("market_id", "type", "lifecycle"):
            if filters.get(key) is not None:
                conditions.append(f"{key}=?")
                values.append(filters[key])
        where = " AND ".join(conditions)
        async with self.connection() as db:
            cursor = await db.execute(
                f"SELECT * FROM rules WHERE {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (*values, limit, offset),
            )
            return await cursor.fetchall()

    async def count_rules(self, filters: Optional[Dict[str, str]] = None) -> int:
        filters = filters or {}
        conditions = ["deleted_at IS NULL"]
        values = []
        for key in ("market_id", "type", "lifecycle"):
            if filters.get(key) is not None:
                conditions.append(f"{key}=?")
                values.append(filters[key])
        where = " AND ".join(conditions)
        async with self.connection() as db:
            cursor = await db.execute(f"SELECT count(*) FROM rules WHERE {where}", values)
            row = await cursor.fetchone()
            return int(row[0])

    async def get_rule(self, rule_id: str) -> Optional[aiosqlite.Row]:
        async with self.connection() as db:
            cursor = await db.execute("SELECT * FROM rules WHERE id=? AND deleted_at IS NULL", (rule_id,))
            return await cursor.fetchone()

    async def save_market(self, market: Dict[str, Any]) -> None:
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute(
                    "INSERT INTO markets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET coin=excluded.coin, symbol=excluded.symbol, "
                    "exchange=excluded.exchange, contract_type=excluded.contract_type, "
                    "price_type=excluded.price_type, availability=excluded.availability, "
                    "tick_size=excluded.tick_size, reason=excluded.reason",
                    (market["id"], market["coin"], market["symbol"], market["exchange"],
                     market["contract_type"], market["price_type"], market["availability"],
                     market["tick_size"], market["reason"]),
                )
                await db.commit()

    async def save_rule(self, rule: Dict[str, Any], expected_version: Optional[int] = None,
                        *, effective_clock=None) -> bool:
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute("BEGIN IMMEDIATE")
                previous = None
                if rule["type"] == "cvd_divergence" and expected_version is not None:
                    async with db.execute("SELECT lifecycle, parameters FROM rules WHERE id=?", (rule["id"],)) as cursor:
                        previous = await cursor.fetchone()
                if expected_version is None:
                    await db.execute(
                        "INSERT INTO rules(id, version, name, market_id, type, parameters, delivery_mode, "
                        "lifecycle, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (rule["id"], rule["version"], rule["name"], rule["market_id"], rule["type"],
                         json.dumps(rule["parameters"]), rule["delivery_mode"], rule["lifecycle"],
                         rule["created_at"], rule["updated_at"]),
                    )
                else:
                    cursor = await db.execute(
                        "UPDATE rules SET version=?, name=?, parameters=?, delivery_mode=?, lifecycle=?, updated_at=? "
                        "WHERE id=? AND version=? AND lifecycle!='completed' AND deleted_at IS NULL",
                        (rule["version"], rule["name"], json.dumps(rule["parameters"]), rule["delivery_mode"],
                         rule["lifecycle"], rule["updated_at"], rule["id"], expected_version),
                    )
                    if cursor.rowcount != 1:
                        await db.rollback()
                        return False
                if rule["type"] == "cvd_divergence" and (
                    previous is None or previous["lifecycle"] != rule["lifecycle"]
                    or json.loads(previous["parameters"]) != rule["parameters"]
                ):
                    await set_effective_line(db, rule, effective_clock() if effective_clock else None)
                await db.commit()
                return True

    async def delete_rule(
        self, rule_id: str, expected_version: int,
    ) -> Literal["deleted", "not_found", "version_conflict"]:
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute("BEGIN IMMEDIATE")
                async with db.execute(
                    "SELECT version FROM rules WHERE id=? AND deleted_at IS NULL", (rule_id,),
                ) as cursor:
                    rule = await cursor.fetchone()
                if rule is None:
                    await db.rollback()
                    return "not_found"
                if rule["version"] != expected_version:
                    await db.rollback()
                    return "version_conflict"
                now = utc_now()
                await db.execute(
                    "UPDATE rules SET deleted_at=?, updated_at=?, version=version+1 WHERE id=?",
                    (now, now, rule_id),
                )
                await db.commit()
                return "deleted"

    async def list_events(self, filters: Optional[Dict[str, str]] = None, limit: int = 20, offset: int = 0) -> list[aiosqlite.Row]:
        filters = filters or {}
        conditions = []
        values = []
        for key in ("kind", "market_id", "rule_id"):
            if filters.get(key) is not None:
                conditions.append(f"e.{key}=?")
                values.append(filters[key])
        if filters.get("delivery_status") is not None:
            conditions.append("j.status=?")
            values.append(filters["delivery_status"])
        if filters.get("from") is not None:
            conditions.append("e.occurred_at>=?")
            values.append(filters["from"])
        if filters.get("to") is not None:
            conditions.append("e.occurred_at<?")
            values.append(filters["to"])
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        async with self.connection() as db:
            cursor = await db.execute(
                "SELECT e.*, j.mode, j.status, j.attempt_count, j.final_channel, j.fallback_triggered, "
                "j.last_attempt_at, j.accepted_at, j.error_code FROM events e "
                f"JOIN notification_jobs j ON j.event_id=e.id{where} "
                "ORDER BY e.created_at DESC, e.id DESC LIMIT ? OFFSET ?",
                (*values, limit, offset),
            )
            return await cursor.fetchall()

    async def count_events(self, filters: Optional[Dict[str, str]] = None) -> int:
        filters = filters or {}
        conditions = []
        values = []
        for key in ("kind", "market_id", "rule_id"):
            if filters.get(key) is not None:
                conditions.append(f"e.{key}=?")
                values.append(filters[key])
        if filters.get("delivery_status") is not None:
            conditions.append("j.status=?")
            values.append(filters["delivery_status"])
        if filters.get("from") is not None:
            conditions.append("e.occurred_at>=?")
            values.append(filters["from"])
        if filters.get("to") is not None:
            conditions.append("e.occurred_at<?")
            values.append(filters["to"])
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        async with self.connection() as db:
            cursor = await db.execute(
                f"SELECT count(*) FROM events e JOIN notification_jobs j ON j.event_id=e.id{where}", values
            )
            row = await cursor.fetchone()
            return int(row[0])

    async def get_event(self, event_id: str) -> Optional[aiosqlite.Row]:
        async with self.connection() as db:
            cursor = await db.execute(
                "SELECT e.*, j.mode, j.status, j.attempt_count, j.final_channel, j.fallback_triggered, "
                "j.last_attempt_at, j.accepted_at, j.error_code FROM events e "
                "JOIN notification_jobs j ON j.event_id=e.id WHERE e.id=?", (event_id,)
            )
            return await cursor.fetchone()

    async def event_count(self) -> int:
        async with self.connection() as db:
            cursor = await db.execute("SELECT count(*) FROM events")
            row = await cursor.fetchone()
            return int(row[0])

    async def save_test_event(self, event_id: str, mode: str, title: str) -> None:
        now = utc_now()
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute("BEGIN IMMEDIATE")
                await db.execute(
                    "INSERT INTO events VALUES (?, 'notification_test', NULL, NULL, ?, ?, ?, NULL, NULL, ?)",
                    (event_id, title, now, now, event_id),
                )
                await db.execute(
                    "INSERT INTO notification_jobs(event_id, mode, status, created_at) VALUES (?, ?, 'pending', ?)",
                    (event_id, mode, now),
                )
                await db.commit()

    async def save_session(self, token: str, username: str, csrf_token: str, expires_at: str) -> None:
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (token, username, csrf_token, expires_at))
                await db.commit()

    async def get_session(self, token: str) -> Optional[aiosqlite.Row]:
        async with self.connection() as db:
            cursor = await db.execute("SELECT * FROM sessions WHERE token=?", (token,))
            return await cursor.fetchone()

    async def delete_session(self, token: str) -> None:
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute("DELETE FROM sessions WHERE token=?", (token,))
                await db.commit()

    async def update_job(self, event_id: str, **values: Any) -> None:
        allowed = {"status", "attempt_count", "final_channel", "fallback_triggered", "last_attempt_at", "accepted_at", "error_code", "next_attempt_at"}
        changes = {key: value for key, value in values.items() if key in allowed}
        if not changes:
            return
        assignments = ", ".join(f"{key}=?" for key in changes)
        async with self.write_lock:
            async with self.connection() as db:
                await db.execute(
                    f"UPDATE notification_jobs SET {assignments} WHERE event_id=?",
                    (*changes.values(), event_id),
                )
                await db.commit()
