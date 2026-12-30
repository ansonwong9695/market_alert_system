"""CVD status, rule evaluation and the independent collection lifecycle."""

import asyncio
from collections import defaultdict
import logging
from time import time_ns
import uuid

from backend.cvd.bars import SourceBar, aggregate, contiguous_suffix
from backend.cvd.collector import CvdCollector
from backend.cvd.contracts import (
    BAR_MS, COVERAGE, HISTORY_BARS, INTERVALS, VENUES, CvdParameters, instrument_id, market_id,
)
from backend.cvd.divergence import examine, timestamp
from backend.cvd.sources.archive import BybitArchive, DAY_MS
from backend.cvd.sources.binance import Binance
from backend.cvd.sources.bybit import Bybit
from backend.cvd.sources.http import SourceError
from backend.cvd.sources.okx import Okx
from backend.cvd.sources.stream import BUFFER_MS, BybitBuffer, BybitStream
from backend.cvd.store import CvdStore

LOGGER = logging.getLogger(__name__)
CLOSE_ATTEMPTS = (3, 10, 20, 30, 60, 90, 110)
CONFIRMATION_TTL = 120_000
PUBLICATION_GRACE = 30_000
PAGE = 98 * BAR_MS


def now_ms() -> int:
    return time_ns() // 1_000_000


class CvdService:
    def __init__(self, settings, database, wake, clock=now_ms):
        self.settings = settings
        self.store = CvdStore(database)
        self.wake = wake
        self.clock = clock
        self.catalog = {}
        self.snapshots = {}
        self.next_history = {}
        self.archive_issues = {}
        self.rules = defaultdict(dict)
        self.assets = tuple(settings.cvd_symbols.split(","))
        self.periods = tuple(settings.cvd_intervals.split(","))
        self.directions = tuple(settings.cvd_directions.split(","))
        self.buffers = {asset: BybitBuffer() for asset in self.assets} if settings.cvd_mode != "off" else {}
        self.live_after = self.clock()

    def sync_rule(self, rule):
        if rule["type"] == "cvd_divergence":
            asset = rule["market_id"].split(":")[-1][:-4]
            self.rules[asset][rule["id"]] = rule

    def remove_rule(self, rule_id, market):
        self.rules[market.split(":")[-1][:-4]].pop(rule_id, None)

    def _catalog_ready(self, asset, venue):
        return venue in self.catalog.get(asset, {}) and self.catalog[asset][venue] is None

    def availability(self, asset, interval):
        if self.settings.cvd_mode == "off":
            return "CVD 已关闭", "parameters.interval", "cvd_off"
        if asset not in self.assets:
            return "该币种尚未开放 CVD", "market_id", "market_unavailable"
        if interval not in self.periods:
            return "该周期尚未开放", "parameters.interval", "unsupported_interval"
        for venue in VENUES:
            reason = self.catalog.get(asset, {}).get(venue, "等待合约目录校验")
            if reason is not None:
                return f"{venue} · {reason}", "market_id", "market_unavailable"
        return None

    def check_parameters(self, asset: str, parameters: CvdParameters):
        issue = self.availability(asset, parameters.interval)
        if issue:
            return issue
        if parameters.direction not in self.directions:
            return "该方向尚未开放", "parameters.direction", "unsupported_direction"
        return None

    def status(self, asset, interval, now):
        issue = self.availability(asset, interval)
        size = BAR_MS * INTERVALS[interval]
        snapshot = self.snapshots.get((asset, interval), {})
        expected = now // BAR_MS * BAR_MS
        expected_interval = now // size * size
        base_complete = snapshot.get("base_end") == expected and snapshot.get("base_complete")
        latest_period_complete = snapshot.get("interval_end") == expected_interval
        base_wait = not base_complete and now - expected < PUBLICATION_GRACE
        period_wait = not latest_period_complete and now - expected_interval < PUBLICATION_GRACE
        base_gap = not (base_complete or base_wait) and (bool(snapshot) or expected > self.live_after)
        period_gap = (not (latest_period_complete or period_wait)
                      and snapshot.get("expected_interval") == expected_interval
                      and bool(snapshot.get("period_gap")))
        catalog = self.catalog.get(asset, {})
        buffer = self.buffers.get(asset)
        sources = []
        for venue in VENUES:
            recent = snapshot.get("source_map", {}).get(venue, {})
            current = recent.get("row") if snapshot.get("base_end") == expected else None
            stale = snapshot.get("period_gap", {}).get(venue) if period_gap else None
            row = stale if stale is not None else current
            venue_reason = catalog.get(venue)
            archive_issue = (
                self.archive_issues.get((asset, row.open_ms // DAY_MS * DAY_MS))
                if row and venue == "bybit" and row.quality in ("gap", "disputed") else None
            )
            sources.append({
                "venue": venue, "instrument_id": instrument_id(asset, venue),
                "source_method": row.method if row else recent.get("last_method"),
                "stream_status": buffer.status if buffer is not None and venue == "bybit" else None,
                "last_trade_at": timestamp(buffer.last.ms) if buffer and buffer.last and venue == "bybit" else None,
                "quality": row.quality if row and not venue_reason else "pending",
                "last_verified_end": recent.get("last_verified_end"),
                "gap_start": timestamp(row.open_ms) if row and row.quality in ("gap", "disputed") else None,
                "reason": venue_reason or archive_issue or (row.reason if row else None),
                "backfill": snapshot.get("backfill", {}).get(venue),
            })
        count = snapshot.get("continuous_bars", 0)
        candidates = snapshot.get("candidates", [])
        if issue:
            status, reason, candidates = "data_unavailable", issue[0], []
        elif buffer and buffer.status in ("disconnected", "overloaded"):
            reason = "Bybit 成交流断开，等待补漏校验" if buffer.status == "disconnected" else "Bybit 逐笔接收超载"
            status, candidates = "data_unavailable", []
        elif base_gap or period_gap:
            pending = [s for s in sources if s["quality"] != "verified"]
            reason = "；".join(f"{s['venue']} · {s['reason'] or '等待收盘校验'}" for s in pending)
            status, reason, count, candidates = "data_unavailable", reason or "该周期包含缺失或待核的 15m 时段", 0, []
        else:
            status = "monitoring" if count >= 8 else "warming_up"
            reason = "本次收盘校验中" if base_wait or period_wait else None
            if count < 8:
                coverage = f"连续历史 {count}/8 根"
                reason = f"{reason}。{coverage}" if reason else coverage
        retry_at = snapshot.get("retry_at")
        history_retry = self.next_history.get(asset, 0)
        if not retry_at and status == "data_unavailable" and history_retry > now:
            retry_at = timestamp(history_retry)
        return {
            "market_id": market_id(asset), "interval": interval, "coverage_id": COVERAGE,
            "asset": asset, "unit": "coin", "supported": issue is None,
            "directions": list(self.directions) if issue is None else [],
            "status": status, "reason": reason, "continuous_bars": count,
            "last_verified_end": snapshot.get("last_verified_end"),
            "next_close_at": timestamp(now // size * size + size) if issue is None else None,
            "retry_at": retry_at, "sources": sources, "candidates": candidates,
        }

    def rule_monitor(self, rule):
        asset = rule["market_id"].split(":")[-1][:-4]
        status = self.status(asset, rule["parameters"]["interval"], self.clock())
        monitor_status, reason = status["status"], status["reason"]
        if status["supported"] and rule["parameters"]["direction"] not in self.directions:
            monitor_status, reason = "data_unavailable", "该方向尚未开放"
        if self.settings.cvd_mode == "observe":
            reason = "仅观察，不发通知" + (f"。{reason}" if reason else "")
        return monitor_status, reason

    async def refresh(self, asset, retry_at=None):
        end = self.clock() // BAR_MS * BAR_MS
        oldest = end - (max(INTERVALS[period] for period in self.periods) * (HISTORY_BARS + 1) + 16) * BAR_MS
        rows = await self.store.bars(asset, oldest, end)
        source_map = {}
        verified_opens = {}
        for venue in VENUES:
            matching = [row for row in rows if row.venue == venue]
            instrument = instrument_id(asset, venue)
            verified_opens[venue] = {
                row.open_ms for row in matching
                if row.quality == "verified" and row.instrument == instrument and row.asset == asset
            }
            latest = next((row for row in reversed(matching) if row.quality == "verified"), None)
            current = next((row for row in reversed(matching) if row.open_ms == end - BAR_MS), None)
            source_map[venue] = {
                "row": current, "last_verified_end": timestamp(latest.open_ms + BAR_MS) if latest else None,
                "last_method": latest.method if latest else None,
            }
        base_complete = all(info["row"] and info["row"].quality == "verified" for info in source_map.values())
        by_key = {(row.open_ms, row.venue): row for row in rows}
        for period in self.periods:
            units = INTERVALS[period]
            period_end = end // (units * BAR_MS) * (units * BAR_MS)
            expected_15m_bars = HISTORY_BARS * units
            window_start = period_end - expected_15m_bars * BAR_MS
            window = range(window_start, period_end, BAR_MS)
            window_start_at, window_end_at = timestamp(window_start), timestamp(period_end)
            backfill = {}
            for venue, opens in verified_opens.items():
                verified = sum(ms in opens for ms in window)
                backfill[venue] = {
                    "window_start_at": window_start_at, "window_end_at": window_end_at,
                    "verified_15m_bars": verified, "expected_15m_bars": expected_15m_bars,
                    "percent": round(verified * 100 / expected_15m_bars, 1),
                }
            bars = contiguous_suffix(aggregate(asset, units, rows))[-HISTORY_BARS:]
            candidates, _ = examine(bars)
            period_gap = {}
            for ms in range(period_end - BAR_MS, period_end - (units + 1) * BAR_MS, -BAR_MS):
                for venue in VENUES:
                    row = by_key.get((ms, venue))
                    if venue not in period_gap and (row is None or row.quality != "verified"):
                        period_gap[venue] = row if row is not None else SourceBar(
                            asset, ms, venue, instrument_id(asset, venue), quality="gap",
                            reason="该周期缺少已验证的收盘数据",
                        )
            self.snapshots[asset, period] = {
                "base_end": end, "base_complete": base_complete, "source_map": source_map,
                "interval_end": bars[-1].end_ms if bars else None,
                "last_verified_end": timestamp(bars[-1].end_ms) if bars else None,
                "continuous_bars": len(bars), "retry_at": timestamp(retry_at) if retry_at else None,
                "period_gap": period_gap, "expected_interval": period_end,
                "backfill": backfill,
                "candidates": [candidate for candidate in candidates
                               if candidate["direction"] in self.directions or "both" in self.directions],
            }

    async def evaluate(self, asset, end, *, replay=False, retry_at=None):
        await self.refresh(asset, retry_at)
        if replay or end <= self.live_after:
            return True
        now = self.clock()
        if now < end:
            return False
        complete = True
        for period in self.periods:
            units = INTERVALS[period]
            if end % (units * BAR_MS):
                continue
            rows = await self.store.bars(asset, end - HISTORY_BARS * units * BAR_MS, end)
            bars = contiguous_suffix(aggregate(asset, units, rows))
            ready = bool(bars and bars[-1].end_ms == end and not self.availability(asset, period)
                         and self._samples_current(row for bar in bars for row in bar.rows))
            if not ready:
                complete = False
                if now - end < CONFIRMATION_TTL:
                    continue
            await self._process_rules(asset, period, end, bars if ready else [], now)
        return complete

    async def _process_rules(self, asset, period, end, bars, now):
        _, signals = examine(bars)
        samples = [row for bar in bars for row in bar.rows]
        if signals and self.settings.cvd_mode == "observe":
            LOGGER.info("CVD observe %s %s %s %s", asset, period, timestamp(end), [s.side for s in signals])
        for rule in tuple(self.rules[asset].values()):
            params = rule["parameters"]
            if (rule["lifecycle"] != "active" or params["interval"] != period
                    or params["coverage_id"] != COVERAGE or params["direction"] not in self.directions):
                continue
            skip = None
            if not bars:
                skip = "data_unavailable"
            elif len(bars) < 8:
                skip = "warming_up"
            elif self.settings.cvd_mode != "live":
                skip = "observe"
            events = []
            if skip is None:
                for signal in signals:
                    if params["direction"] not in ("both", signal.side):
                        continue
                    evidence = signal.evidence(asset, period, now)
                    key = "|".join(("cvd", rule["id"], COVERAGE, period, signal.side,
                                    str(signal.bars[signal.a].open_ms), str(signal.bars[signal.b].open_ms)))
                    label = "底背离" if signal.side == "bottom" else "顶背离"
                    title = f"{asset} 永续 · {period} {label}已确认"
                    events.append((f"evt_{uuid.uuid4().hex}", title, evidence, key))
            if await self.store.commit(rule, end, samples, events, skip, self.clock,
                                       samples_current=self._samples_current):
                self.wake.set()

    def _samples_current(self, samples):
        for row in samples:
            if row.venue != "bybit" or row.method not in ("ws", "ws_rest"):
                continue
            buffer = self.buffers[row.asset]
            if row.open_ms in buffer.disputed:
                return False
            if row.open_ms in buffer.quantities and buffer.quantities[row.open_ms] != (row.buy, row.sell):
                return False
        return True

    async def run(self):
        self.live_after = self.clock()
        adapters = (Binance(self.settings), Okx(self.settings), Bybit(self.settings))
        archive = BybitArchive(self.settings)
        collector = CvdCollector(self.store, *adapters, self.buffers, self.clock, permitted=self._catalog_ready)
        tasks = [asyncio.create_task(self._catalog_loop(adapters), name="cvd-catalog")]
        for asset in self.assets:
            stream = BybitStream(self.settings, adapters[2], {asset: self.buffers[asset]}, self.clock)
            tasks.extend([
                asyncio.create_task(stream.run(), name=f"cvd-bybit-{asset}"),
                asyncio.create_task(self._live_loop(asset, collector), name=f"cvd-close-{asset}"),
                asyncio.create_task(self._history_loop(asset, collector), name=f"cvd-history-{asset}"),
                asyncio.create_task(self._archive_loop(asset, collector, archive), name=f"cvd-archive-{asset}"),
            ])
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*(adapter.client.aclose() for adapter in (*adapters, archive)))

    async def _catalog_loop(self, adapters):
        while True:
            catalogs = await asyncio.gather(*(api.catalog(self.assets) for api in adapters), return_exceptions=True)
            for asset in self.assets:
                reasons = {}
                for venue, catalog in zip(VENUES, catalogs):
                    result = catalog.get(asset) if isinstance(catalog, dict) else catalog
                    if result is True:
                        reasons[venue] = None
                    elif isinstance(result, BaseException):
                        reason = str(result) if isinstance(result, SourceError) else type(result).__name__
                        reasons[venue] = f"合约目录请求失败 · {reason}"
                    else:
                        reasons[venue] = "未核验到交易中的 USDT 线性永续"
                self.catalog[asset] = reasons
            ready = all(all(reason is None for reason in item.values()) for item in self.catalog.values())
            await asyncio.sleep(1800 if ready else 60)

    async def _sleep_until(self, ms):
        await asyncio.sleep(max(0, (ms - self.clock()) / 1000))

    async def _live_loop(self, asset, collector):
        end = (self.live_after // BAR_MS + 1) * BAR_MS
        while True:
            finished = False
            for index, delay in enumerate(CLOSE_ATTEMPTS):
                await self._sleep_until(end + delay * 1000)
                now = self.clock()
                if now >= end + CONFIRMATION_TTL:
                    break
                next_attempt = CLOSE_ATTEMPTS[index + 1] if index + 1 < len(CLOSE_ATTEMPTS) else 120
                try:
                    if any(self._catalog_ready(asset, venue) for venue in VENUES):
                        budget = min(8, (end + CONFIRMATION_TTL - now) / 1000)
                        await asyncio.wait_for(collector.poll(asset, end - BAR_MS, end), timeout=budget)
                except asyncio.TimeoutError:
                    pass
                except Exception as exc:
                    LOGGER.warning("CVD close %s · %s", asset, type(exc).__name__)
                try:
                    if await self.evaluate(asset, end, retry_at=end + next_attempt * 1000):
                        await self.refresh(asset)
                        finished = True
                        LOGGER.info("CVD close %s %s · verified in %dms", asset, timestamp(end), self.clock() - end)
                        break
                except Exception as exc:
                    LOGGER.warning("CVD evaluate %s · %s", asset, type(exc).__name__)
            if not finished:
                await self._sleep_until(end + CONFIRMATION_TTL)
                try:
                    complete = await self.evaluate(asset, end)
                    LOGGER.info("CVD close deadline %s %s · %s", asset, timestamp(end),
                                "late" if complete else "incomplete")
                except Exception as exc:
                    LOGGER.warning("CVD deadline %s · %s", asset, type(exc).__name__)
            end = max(end + BAR_MS, (self.clock() // BAR_MS + 1) * BAR_MS)

    def _newest_historical_end(self):
        now = self.clock()
        newest = now // BAR_MS * BAR_MS
        if newest > self.live_after and now - newest <= CONFIRMATION_TTL:
            newest -= BAR_MS
        return newest

    async def _history_loop(self, asset, collector):
        bootstrapped = set()
        while True:
            try:
                available = {venue for venue in VENUES if self._catalog_ready(asset, venue)}
                if available:
                    await self._history_pass(asset, collector, available <= bootstrapped)
                    bootstrapped.update(available)
                    if asset == self.assets[0]:
                        await self.store.cleanup(self.clock() - self.settings.cvd_retention_days * DAY_MS)
            except Exception as exc:
                LOGGER.warning("CVD history %s · %s", asset, type(exc).__name__)
            delay = 300 if len(bootstrapped) == len(VENUES) else 30
            self.next_history[asset] = self.clock() + delay * 1000
            await asyncio.sleep(delay)

    async def _history_pass(self, asset, collector, bootstrapped):
        newest = self._newest_historical_end()
        required = max(HISTORY_BARS * max(INTERVALS[p] for p in self.periods) + 15, 96)
        oldest = newest - required * BAR_MS
        if not bootstrapped:
            # Near-to-far pages remain independent of archive availability.
            for stop in range(newest, oldest, -PAGE):
                await self._history_poll(asset, collector, max(oldest, stop - PAGE), stop)
        else:
            stored = await self.store.bars(asset, newest - DAY_MS, newest)
            verified = {(r.open_ms, r.venue) for r in stored if r.quality == "verified"}
            retry = {newest - BAR_MS * step for step in (1, 2, 3)}
            for ms in range(newest - DAY_MS, newest, BAR_MS):
                venues = VENUES if ms >= newest - BUFFER_MS else VENUES[:2]
                if any((ms, venue) not in verified for venue in venues):
                    retry.add(ms)
            # Coalesce nearby holes into bounded pages, sorted from the most recent page.
            while retry:
                stop = max(retry) + BAR_MS
                page = {ms for ms in retry if stop - PAGE <= ms < stop}
                await self._history_poll(asset, collector, min(page), stop)
                retry.difference_update(page)
        await self.refresh(asset)

    async def _archive_loop(self, asset, collector, archive):
        retry_at = {}
        while True:
            now = self.clock()
            today = now // DAY_MS * DAY_MS
            cutoff = today - self.settings.cvd_retention_days * DAY_MS
            try:
                if self._catalog_ready(asset, "bybit"):
                    targets = await self.store.archive_targets(asset, cutoff, today, DAY_MS)
                    for day in targets:
                        if retry_at.get(day, 0) > self.clock():
                            continue
                        try:
                            volumes = await archive.day(asset, day)
                            await self._history_poll(asset, collector, day, day + DAY_MS, volumes)
                            self.archive_issues.pop((asset, day), None)
                            retry_at[day] = self.clock() + 6 * 3_600_000
                            await self.refresh(asset)
                        except Exception as exc:
                            reason = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
                            LOGGER.info("CVD archive %s %s · %s", asset, timestamp(day), reason)
                            self.archive_issues[asset, day] = f"等待 Bybit 日归档校验 · {reason}"
                            retry_at[day] = self.clock() + 30 * 60_000
                    for day in tuple(retry_at):
                        if day < cutoff:
                            del retry_at[day]
                            self.archive_issues.pop((asset, day), None)
            except Exception as exc:
                LOGGER.warning("CVD archive schedule %s · %s", asset, type(exc).__name__)
            await asyncio.sleep(300)

    async def _history_poll(self, asset, collector, start, stop, volumes=None):
        if stop <= start:
            return
        # Give the live scheduler the first publication window when a job is ready to start.
        current = self.clock()
        latest = current // BAR_MS * BAR_MS
        if latest > self.live_after and current - latest < PUBLICATION_GRACE:
            await self._sleep_until(latest + PUBLICATION_GRACE)
        await collector.poll(asset, start, stop, historical=True, archive=volumes)
        await asyncio.sleep(0.25)
        await collector.poll(asset, start, stop, historical=True, archive=volumes)
