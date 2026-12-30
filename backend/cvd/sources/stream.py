"""Bounded Bybit stream aggregation and overlap-proven recovery."""

import asyncio
from collections import defaultdict
from decimal import localcontext

import orjson
from websockets.asyncio.client import connect

from backend.cvd.bars import SourceBar, ZERO, checked_bar
from backend.cvd.contracts import BAR_MS, instrument_id
from backend.cvd.sources.bybit import Execution, WS_URL
from backend.cvd.sources.http import SourceError

BUFFER_MS = 2 * 60 * 60 * 1_000
MAX_FRAME_DELAY_MS = 15_000


class BybitBuffer:
    def __init__(self, limit=600_000):
        self.limit = limit
        self.ids = {}
        self.ids_by_bar = defaultdict(set)
        self.quantities = {}
        self.disputed = set()
        self.recovered = set()
        self.spans = []
        self.since = None
        self.before = None
        self.before_since = None
        self.first = None
        self.last = None
        self.status = "connecting"
        self.lagging = False
        self.generation = 0

    def connect(self, now):
        self.generation += 1
        self.since = now
        self.first = None
        self.status = "live"
        self.lagging = False

    def disconnect(self, now):
        if self.since is not None:
            self.before, self.before_since = self.last, self.since
            self.spans.append((self.since, min(now, self.last.ms) if self.last else self.since))
        self.since = None
        self.first = None
        self.status = "disconnected"
        self.generation += 1

    def purge(self, now):
        floor = (now - BUFFER_MS) // BAR_MS * BAR_MS
        for start in tuple(self.ids_by_bar):
            if start < floor:
                for trade_id in self.ids_by_bar.pop(start):
                    self.ids.pop(trade_id)
                self.quantities.pop(start, None)
        self.disputed = {start for start in self.disputed if start >= floor}
        self.recovered = {start for start in self.recovered if start >= floor}
        self.spans = [(start, end) for start, end in self.spans if end >= floor]
        if self.status == "overloaded" and not self.lagging and len(self.ids) < self.limit:
            self.status = "live" if self.since is not None else "disconnected"

    def frame(self, sent_ms, now):
        if isinstance(sent_ms, int):
            self.lagging = now - sent_ms > MAX_FRAME_DELAY_MS
            if self.lagging:
                self.status = "overloaded"
                self.disputed.update((sent_ms // BAR_MS * BAR_MS, now // BAR_MS * BAR_MS))
            elif self.status == "overloaded" and len(self.ids) < self.limit:
                self.status = "live"

    def add(self, trade, now, *, from_ws=True):
        start = trade.ms // BAR_MS * BAR_MS
        if trade.ms < now - BUFFER_MS or trade.ms > now + 10_000:
            if from_ws and trade.ms > now + 10_000:
                self.disputed.add(now // BAR_MS * BAR_MS)
            return
        previous = self.ids.get(trade.trade_id)
        if previous is not None:
            if previous != trade:
                self.disputed.update((start, previous.ms // BAR_MS * BAR_MS))
            return
        if len(self.ids) >= self.limit:
            self.purge(now)
            if len(self.ids) >= self.limit:
                self.disputed.add(start)
                self.status = "overloaded"
                return
        self.ids[trade.trade_id] = trade
        self.ids_by_bar[start].add(trade.trade_id)
        buy, sell = self.quantities.get(start, (ZERO, ZERO))
        with localcontext() as ctx:
            ctx.prec = 50
            self.quantities[start] = (buy + trade.size, sell) if trade.side == "Buy" else (buy, sell + trade.size)
        if from_ws:
            if self.first is None:
                self.first = trade
            if self.last is None or trade.ms >= self.last.ms:
                self.last = trade

    def recover(self, trades, now):
        if not trades or self.first is None or self.since is None:
            return False
        trades = [trade for trade in trades if now - BUFFER_MS <= trade.ms <= now + 10_000]
        indexed = {}
        conflict = False
        for trade in trades:
            previous = indexed.get(trade.trade_id, self.ids.get(trade.trade_id))
            if previous is not None and previous != trade:
                self.disputed.update((trade.ms // BAR_MS * BAR_MS, previous.ms // BAR_MS * BAR_MS))
                conflict = True
            indexed[trade.trade_id] = trade
        if conflict or indexed.get(self.first.trade_id) != self.first:
            return False
        earliest = min(trade.ms for trade in trades)
        if self.before is not None:
            if indexed.get(self.before.trade_id) != self.before:
                return False
            covered_since = self.before_since
        else:
            if earliest > self.since // BAR_MS * BAR_MS:
                return False
            covered_since = earliest
        original = self.since
        for trade in trades:
            self.add(trade, now, from_ws=False)
        self.since = min(original, covered_since)
        repair_start = earliest if self.before is None else self.before.ms
        self.recovered.update(range(repair_start // BAR_MS * BAR_MS, original // BAR_MS * BAR_MS + BAR_MS, BAR_MS))
        self.before = None
        return True

    def bar(self, asset, start, total, now):
        instrument = instrument_id(asset, "bybit")
        if start in self.disputed:
            return SourceBar(asset, start, "bybit", instrument, total=total, quality="disputed",
                             reason="Bybit 成交 ID 冲突、逐笔异常或内存容量不足")
        end = start + BAR_MS
        covered = any(left <= start and right >= end for left, right in self.spans)
        covered |= self.since is not None and self.since <= start and end <= now
        if not covered:
            return SourceBar(asset, start, "bybit", instrument, total=total, quality="gap",
                             reason="Bybit 无法证明逐笔覆盖完整时段")
        buy, sell = self.quantities.get(start, (ZERO, ZERO))
        return checked_bar(asset, start, "bybit", buy, sell, total, "ws_rest" if start in self.recovered else "ws")


class BybitStream:
    def __init__(self, settings, adapter, buffers, clock):
        self.settings = settings
        self.adapter = adapter
        self.buffers = buffers
        self.clock = clock
        self.topics = {f"publicTrade.{instrument_id(asset, 'bybit')}": asset for asset in buffers}

    async def repair(self, asset, generation):
        buffer = self.buffers[asset]
        for delay in (0, 1, 3):
            if delay:
                await asyncio.sleep(delay)
            if buffer.generation != generation:
                return
            try:
                trades = await self.adapter.recent(asset)
            except (SourceError, KeyError, TypeError, ValueError):
                continue
            if buffer.generation != generation:
                return
            if buffer.recover(trades, self.clock()):
                return

    async def run(self):
        delay = 1
        while True:
            repairs = {}
            try:
                async with connect(WS_URL, proxy=self.settings.websocket_proxy(WS_URL), open_timeout=8,
                                   ping_interval=20, ping_timeout=15, max_queue=(16, 4),
                                   max_size=2 * 1024 * 1024, close_timeout=2) as ws:
                    await ws.send(orjson.dumps({"op": "subscribe", "args": list(self.topics)}).decode())
                    loop = asyncio.get_running_loop()
                    ack_deadline = loop.time() + 8
                    ping_at, pong_deadline = loop.time() + 20, None
                    subscribed = False
                    while True:
                        deadlines = [ping_at]
                        if not subscribed:
                            deadlines.append(ack_deadline)
                        if pong_deadline is not None:
                            deadlines.append(pong_deadline)
                        try:
                            raw = await asyncio.wait_for(ws.recv(), max(0, min(deadlines) - loop.time()))
                        except asyncio.TimeoutError:
                            current = loop.time()
                            if (not subscribed and current >= ack_deadline
                                    or pong_deadline is not None and current >= pong_deadline):
                                raise SourceError("Bybit WebSocket 订阅或心跳超时")
                            if current >= ping_at:
                                await ws.send('{"op":"ping"}')
                                ping_at, pong_deadline = current + 20, current + 10
                                for buffer in self.buffers.values():
                                    buffer.purge(self.clock())
                            continue
                        message = orjson.loads(raw)
                        if message.get("op") == "subscribe":
                            if not message.get("success"):
                                raise SourceError("Bybit WebSocket 订阅失败")
                            if not subscribed:
                                for buffer in self.buffers.values():
                                    buffer.connect(self.clock())
                                delay, subscribed = 1, True
                            continue
                        if message.get("op") == "pong" or message.get("ret_msg") == "pong":
                            pong_deadline = None
                            continue
                        asset = self.topics.get(message.get("topic"))
                        if not subscribed or asset is None:
                            continue
                        buffer = self.buffers[asset]
                        now = self.clock()
                        buffer.frame(message.get("ts"), now)
                        for row in message["data"]:
                            try:
                                if row["s"] != instrument_id(asset, "bybit"):
                                    raise ValueError("unexpected instrument")
                                buffer.add(Execution.from_ws(row), now)
                            except (KeyError, TypeError, ValueError):
                                start = now // BAR_MS * BAR_MS
                                buffer.disputed.update((start, start - BAR_MS))
                        if buffer.first is not None and asset not in repairs:
                            repairs[asset] = asyncio.create_task(self.repair(asset, buffer.generation))
                        # A busy socket can have buffered messages ready indefinitely.
                        await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                for buffer in self.buffers.values():
                    buffer.disconnect(self.clock())
                for task in repairs.values():
                    task.cancel()
                await asyncio.gather(*repairs.values(), return_exceptions=True)
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)
