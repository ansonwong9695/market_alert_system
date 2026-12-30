"""Two-observation validation and isolated exchange failure handling."""

import asyncio
from dataclasses import replace

from backend.cvd.bars import SourceBar, ZERO, checked_bar
from backend.cvd.contracts import BAR_MS, VENUES, instrument_id
from backend.cvd.sources.http import SourceError


class CvdCollector:
    def __init__(self, store, binance, okx, bybit, buffers, clock, *, permitted=None):
        self.store = store
        self.binance = binance
        self.okx = okx
        self.bybit = bybit
        self.buffers = buffers
        self.clock = clock
        self.permitted = permitted
        self.observations = {}
        self.asset_locks = {asset: asyncio.Lock() for asset in buffers}

    async def poll(self, asset, start, end, *, historical=False, archive=None):
        # Each venue is independent, including transport and parsing failures.
        async def fetch(venue):
            if self.permitted is not None and not self.permitted(asset, venue):
                return SourceError("等待核验交易中的 USDT 线性永续盘口")
            if venue == "binance":
                return await self.binance.bars(asset, start, end)
            if venue == "okx":
                return await self.okx.bars(asset, start, end, historical=historical)
            return await self.bybit.totals(asset, start, end)

        responses = await asyncio.gather(*(fetch(venue) for venue in VENUES), return_exceptions=True)
        now = self.clock()
        async with self.asset_locks[asset]:
            previous = {(row.open_ms, row.venue): row for row in await self.store.bars(asset, start, end)}
            changes = []
            for ms in range(start, min(end, now // BAR_MS * BAR_MS), BAR_MS):
                for venue, response in zip(VENUES, responses):
                    key = (asset, ms, venue)
                    old = previous.get((ms, venue))
                    row = self._row(asset, ms, venue, response, now, archive)
                    if venue == "bybit" and archive is None and old and old.method == "archive" and old.revision:
                        has_conflict = not isinstance(response, BaseException) and ms in response[1]
                        if has_conflict or row.total is not None and row.total != old.total:
                            row = replace(old, quality="disputed", reason="Bybit 已归档时段的 K 线总量待复核")
                        else:
                            continue
                    if row.quality in ("gap", "disputed"):
                        self.observations.pop(key, None)
                        if old and old.quality == "verified" and row.quality == "gap":
                            # A transient request failure cannot revoke independently verified history.
                            continue
                        if old and row.buy is None and row.sell is None:
                            row = replace(row, buy=old.buy, sell=old.sell, total=row.total if row.total is not None else old.total,
                                          ohlc=old.ohlc, method=row.method or old.method)
                    else:
                        observation = self.observations.get(key)
                        if (old and old.quality == "verified" and old.values == row.values
                                or observation is not None and observation[0] == row.values
                                and observation[1] < now <= observation[1] + 600_000):
                            row = replace(row, quality="verified", reason=None)
                        else:
                            row = replace(row, quality="pending", reason="等待第二次一致校验")
                        self.observations[key] = (row.values, now)
                    if old is None or replace(row, revision=old.revision) != old:
                        changes.append(row)
            await self.store.save_bars(changes, now)
        # The observation window is independent of retained database history.
        self.observations = {key: value for key, value in self.observations.items() if value[1] >= now - 600_000}

    def _row(self, asset, ms, venue, response, now, archive):
        instrument = instrument_id(asset, venue)
        if isinstance(response, BaseException):
            reason = str(response) if isinstance(response, SourceError) else type(response).__name__
            return SourceBar(asset, ms, venue, instrument, quality="gap", reason=reason)
        rows, conflicts = response
        if ms in conflicts:
            return SourceBar(asset, ms, venue, instrument, quality="disputed", reason="同一收盘时间行冲突或格式无效")
        if ms not in rows:
            return SourceBar(asset, ms, venue, instrument, quality="gap", reason="交易所尚未提供该时段收盘数据")
        if venue != "bybit":
            return rows[ms]
        if archive is not None and (ms in archive or rows[ms] == ZERO):
            buy, sell = archive.get(ms, (ZERO, ZERO))
            return checked_bar(asset, ms, venue, buy, sell, rows[ms], "archive")
        return self.buffers[asset].bar(asset, ms, rows[ms], now)
