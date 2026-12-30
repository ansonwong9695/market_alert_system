"""Independent, bounded reconstruction from a complete Bybit UTC day archive."""

import asyncio
import csv
from datetime import datetime, timezone
import gzip
import io
from tempfile import TemporaryFile
import threading
from decimal import localcontext

from backend.cvd.bars import ZERO, number
from backend.cvd.contracts import BAR_MS, instrument_id
from backend.cvd.sources.bybit import Execution
from backend.cvd.sources.http import SourceError

ORIGIN = "https://public.bybit.com"
DAY_MS = 86_400_000
MAX_COMPRESSED = 512 * 1024 * 1024
MAX_IDS_PER_BAR = 600_000


def parse_archive(file, asset, day, stopped):
    """Parse a whole gzip (including its trailer) before trusting any slice."""
    symbol = instrument_id(asset, "bybit")
    latest = day
    seen = {}
    volumes = {}
    with gzip.GzipFile(fileobj=file) as zipped, io.TextIOWrapper(zipped, encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        fields = {"timestamp", "symbol", "side", "size", "price", "trdMatchID"}
        if not reader.fieldnames or not fields <= set(reader.fieldnames):
            raise ValueError("unexpected Bybit archive columns")
        with localcontext() as ctx:
            ctx.prec = 50
            for index, row in enumerate(reader):
                if index % 1024 == 0 and stopped.is_set():
                    raise ValueError("archive parsing cancelled")
                instant = number(row["timestamp"])
                ms = int(instant * 1000)
                start = ms // BAR_MS * BAR_MS
                if not day <= ms < day + DAY_MS or row["symbol"] != symbol:
                    raise ValueError("archive trade outside expected UTC day or instrument")
                if start < latest - BAR_MS:
                    raise ValueError("archive trade too far out of order to verify")
                if start > latest:
                    latest = start
                    for old in tuple(seen):
                        if old < start - BAR_MS:
                            del seen[old]
                trade = Execution.parse(row["trdMatchID"], ms, row["side"], row["price"], row["size"])
                previous = next((bucket[trade.trade_id] for bucket in seen.values() if trade.trade_id in bucket), None)
                if previous is not None:
                    if previous != (instant, trade):
                        raise ValueError("conflicting archive trade ID")
                    continue
                bucket = seen.setdefault(start, {})
                if len(bucket) >= MAX_IDS_PER_BAR:
                    raise ValueError("archive slice exceeds ID capacity")
                bucket[trade.trade_id] = (instant, trade)
                buy, sell = volumes.get(start, (ZERO, ZERO))
                volumes[start] = (buy + trade.size, sell) if trade.side == "Buy" else (buy, sell + trade.size)
    if not volumes:
        raise ValueError("empty archive")
    return volumes


class BybitArchive:
    def __init__(self, settings):
        self.client = settings.http_client(ORIGIN, timeout=10)
        self.slot = asyncio.Semaphore(1)

    async def day(self, asset, day):
        symbol = instrument_id(asset, "bybit")
        date = datetime.fromtimestamp(day / 1000, timezone.utc).date().isoformat()
        url = f"{ORIGIN}/trading/{symbol}/{symbol}{date}.csv.gz"
        async with self.slot:
            return await asyncio.wait_for(self._read(url, asset, day), timeout=240)

    async def _read(self, url, asset, day):
        with TemporaryFile() as compressed:
            size = 0
            async with self.client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if not response.is_success:
                    raise SourceError(f"Bybit 日归档 HTTP {response.status_code}")
                async for chunk in response.aiter_raw(256 * 1024):
                    size += len(chunk)
                    if size > MAX_COMPRESSED:
                        raise SourceError("Bybit 日归档超过压缩文件容量上限")
                    await asyncio.to_thread(compressed.write, chunk)
            compressed.seek(0)
            stopped = threading.Event()
            task = asyncio.create_task(asyncio.to_thread(parse_archive, compressed, asset, day, stopped))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                stopped.set()
                await asyncio.gather(task, return_exceptions=True)
                raise
