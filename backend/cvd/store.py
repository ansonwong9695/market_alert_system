"""SQLite CVD migrations, versioned source rows and atomic rule evaluation."""

import json
from datetime import datetime
from decimal import Decimal

from backend.cvd.bars import SourceBar, text
from backend.cvd.contracts import BAR_MS, COVERAGE, VENUES, instrument_id, market_id
from backend.cvd.divergence import EPOCH, revision_key, timestamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS cvd_bars_15m (
    coverage_id TEXT NOT NULL, market_id TEXT NOT NULL,
    open_ms INTEGER NOT NULL, venue TEXT NOT NULL CHECK (venue IN ('binance','okx','bybit')),
    instrument_id TEXT NOT NULL, asset TEXT NOT NULL, unit TEXT NOT NULL CHECK (unit='coin'),
    buy_qty TEXT, sell_qty TEXT, total_qty TEXT, ohlc TEXT,
    source_method TEXT CHECK (source_method IN ('rest','ws','ws_rest','archive')),
    quality TEXT NOT NULL CHECK (quality IN ('pending','verified','gap','disputed')),
    reason TEXT, revision INTEGER NOT NULL, checked_at INTEGER NOT NULL,
    PRIMARY KEY (coverage_id, market_id, open_ms, venue, instrument_id)
);
CREATE INDEX IF NOT EXISTS idx_cvd_quality ON cvd_bars_15m(quality, checked_at);
CREATE INDEX IF NOT EXISTS idx_cvd_retention ON cvd_bars_15m(open_ms);
CREATE TABLE IF NOT EXISTS cvd_rule_state (
    rule_id TEXT PRIMARY KEY REFERENCES rules(id),
    effective_after INTEGER NOT NULL, last_evaluated_end INTEGER,
    last_skipped_end INTEGER, skip_reason TEXT, updated_at INTEGER NOT NULL
);
"""

UPSERT = """
INSERT INTO cvd_bars_15m (
    coverage_id, market_id, open_ms, venue, instrument_id, asset, unit, buy_qty,
    sell_qty, total_qty, ohlc, source_method, quality, reason, revision, checked_at
) VALUES (?, ?, ?, ?, ?, ?, 'coin', ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(coverage_id, market_id, open_ms, venue, instrument_id) DO UPDATE SET
    revision=cvd_bars_15m.revision + CASE WHEN excluded.quality='verified' AND (
        revision=0 OR buy_qty IS NOT excluded.buy_qty OR sell_qty IS NOT excluded.sell_qty
        OR total_qty IS NOT excluded.total_qty OR ohlc IS NOT excluded.ohlc) THEN 1 ELSE 0 END,
    buy_qty=CASE WHEN excluded.quality='verified' OR revision=0 THEN excluded.buy_qty ELSE buy_qty END,
    sell_qty=CASE WHEN excluded.quality='verified' OR revision=0 THEN excluded.sell_qty ELSE sell_qty END,
    total_qty=CASE WHEN excluded.quality='verified' OR revision=0 THEN excluded.total_qty ELSE total_qty END,
    ohlc=CASE WHEN excluded.quality='verified' OR revision=0 THEN excluded.ohlc ELSE ohlc END,
    source_method=excluded.source_method, quality=excluded.quality, reason=excluded.reason,
    checked_at=excluded.checked_at
"""

SELECT_BARS = """
SELECT * FROM cvd_bars_15m WHERE coverage_id=? AND market_id=? AND open_ms>=? AND open_ms<?
ORDER BY open_ms, CASE venue WHEN 'binance' THEN 0 WHEN 'okx' THEN 1 ELSE 2 END, instrument_id
"""


def milliseconds(iso):
    elapsed = datetime.fromisoformat(iso.replace("Z", "+00:00")) - EPOCH
    return (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


def canonical(value):
    if value is None:
        return None
    if not value:
        return "0"
    digits = text(value)
    return digits.rstrip("0").rstrip(".") if "." in digits else digits


async def set_effective_line(db, rule, now=None):
    now = max(milliseconds(rule["updated_at"]), now or 0)
    await db.execute(
        "INSERT INTO cvd_rule_state(rule_id, effective_after, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(rule_id) DO UPDATE SET effective_after=excluded.effective_after, "
        "updated_at=excluded.updated_at, last_skipped_end=NULL, skip_reason=NULL",
        (rule["id"], now, now),
    )


class CvdStore:
    def __init__(self, database):
        self.database = database

    async def save_bars(self, rows, now):
        values = [
            (r.coverage, market_id(r.asset), r.open_ms, r.venue, r.instrument, r.asset,
             canonical(r.buy), canonical(r.sell), canonical(r.total),
             json.dumps([canonical(price) for price in r.ohlc]) if r.ohlc else None,
             r.method, r.quality, r.reason, int(r.quality == "verified"), now)
            for r in rows
        ]
        if values:
            async with self.database.write_lock, self.database.connection() as db:
                await db.executemany(UPSERT, values)
                await db.commit()

    async def bars(self, asset, start, end, connection=None):
        params = (COVERAGE, market_id(asset), start, end)
        if connection is None:
            async with self.database.connection() as db:
                return await self.bars(asset, start, end, connection=db)
        async with connection.execute(SELECT_BARS, params) as cursor:
            return [
                SourceBar(row["asset"], row["open_ms"], row["venue"], row["instrument_id"],
                          *[Decimal(row[key]) if row[key] is not None else None for key in ("buy_qty", "sell_qty", "total_qty")],
                          row["source_method"], row["quality"], row["reason"],
                          tuple(map(Decimal, json.loads(row["ohlc"]))) if row["ohlc"] else None,
                          row["revision"], row["coverage_id"])
                for row in await cursor.fetchall()
            ]

    async def archive_targets(self, asset, oldest, today, day_ms):
        async with self.database.connection() as db:
            async with db.execute(
                "SELECT DISTINCT (open_ms / ?) * ? AS day FROM cvd_bars_15m "
                "WHERE coverage_id=? AND market_id=? AND venue='bybit' AND open_ms>=? AND open_ms<? "
                "AND (quality!='verified' OR (source_method='archive' AND open_ms>=?)) ORDER BY day DESC",
                (day_ms, day_ms, COVERAGE, market_id(asset), oldest, today, today - 2 * day_ms),
            ) as cursor:
                return [record[0] for record in await cursor.fetchall()]

    async def cleanup(self, cutoff):
        async with self.database.write_lock, self.database.connection() as db:
            await db.execute(
                "DELETE FROM cvd_bars_15m WHERE rowid IN "
                "(SELECT rowid FROM cvd_bars_15m WHERE open_ms<? ORDER BY open_ms LIMIT 1000)", (cutoff,),
            )
            await db.commit()

    async def rule_state(self, rule_id):
        async with self.database.connection() as db:
            async with db.execute("SELECT * FROM cvd_rule_state WHERE rule_id=?", (rule_id,)) as cursor:
                return await cursor.fetchone()

    async def commit(self, rule, end, samples, events, skip_reason, clock, *, samples_current=None):
        """Check the rule and bar revisions, then write both directions and the cursor."""
        async with self.database.write_lock, self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute(
                "SELECT r.*, s.effective_after, s.last_evaluated_end FROM rules r "
                "JOIN cvd_rule_state s ON s.rule_id=r.id WHERE r.id=? AND r.deleted_at IS NULL",
                (rule["id"],),
            ) as cursor:
                current = await cursor.fetchone()
            if (current is None or current["type"] != "cvd_divergence" or current["version"] != rule["version"]
                    or current["market_id"] != rule["market_id"] or current["lifecycle"] != "active"
                    or json.loads(current["parameters"]) != rule["parameters"] or end <= current["effective_after"]
                    or (current["last_evaluated_end"] is not None and end <= current["last_evaluated_end"])):
                return 0
            if samples:
                stored = await self.bars(samples[0].asset, samples[0].open_ms, end, connection=db)
                if stored != list(samples) or any(row.quality != "verified" for row in stored):
                    return 0
            if samples_current is not None and not samples_current(samples):
                return 0
            now = clock()
            if now < end:
                return 0
            if now - end > 120_000:
                skip_reason = skip_reason or "confirmation_expired"
            inserted = 0
            if skip_reason is None:
                for event_id, title, evidence, key in events:
                    inserted += await self.database.insert_trigger(
                        db, event_id, rule, evidence, timestamp(end), key, timestamp(now), title=title,
                    )
            await db.execute(
                "UPDATE cvd_rule_state SET last_evaluated_end=?, updated_at=?, "
                "last_skipped_end=CASE WHEN ? IS NULL THEN last_skipped_end ELSE ? END, "
                "skip_reason=COALESCE(?, skip_reason) WHERE rule_id=?",
                (end, now, skip_reason, end, skip_reason, rule["id"]),
            )
            if inserted and (clock() - end > 120_000
                             or samples_current is not None and not samples_current(samples)):
                await db.rollback()
                return 0
            await db.commit()
            return inserted

    async def data_revised(self, evidence):
        first = milliseconds(evidence["baseline_at"])
        end = milliseconds(evidence["confirmed_at"])
        rows = await self.bars(evidence["asset"], first, end)
        expected = [(ms, venue, instrument_id(evidence["asset"], venue))
                    for ms in range(first, end, BAR_MS) for venue in VENUES]
        if expected != [(r.open_ms, r.venue, r.instrument) for r in rows]:
            return None
        return revision_key(rows) != evidence["revision_key"]
