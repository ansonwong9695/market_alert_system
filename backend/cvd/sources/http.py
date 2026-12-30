"""Rate-limited public HTTP requests with bounded retry delays."""

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math

import httpx

from backend.cvd.bars import open_time


class SourceError(Exception):
    """Safe description of an exchange response failure."""


class PublicHTTP:
    def __init__(self, settings, origin):
        self.origin = origin
        self.client = settings.http_client(origin, timeout=5)
        self.in_flight = asyncio.Semaphore(2)
        self.start_lock = asyncio.Lock()
        self.next_start = 0.0

    rate_interval = 0.25

    def throttle_code(self, document):
        return None

    async def get(self, path, params=None):
        loop = asyncio.get_running_loop()
        for attempt in range(3):
            delay = 0.5 * 2 ** attempt
            async with self.in_flight:
                async with self.start_lock:
                    await asyncio.sleep(max(0, self.next_start - loop.time()))
                    self.next_start = loop.time() + self.rate_interval
                try:
                    response = await self.client.get(self.origin + path, params=params)
                    if response.is_success:
                        document = response.json()
                        code = self.throttle_code(document)
                        if code is None:
                            return document
                        failure, throttled = f"交易所限频 {code}", True
                    else:
                        status = response.status_code
                        failure = f"HTTP {status}"
                        throttled = status in (418, 429)
                        if not throttled and status < 500:
                            raise SourceError(failure)
                    if throttled:
                        delay = max(delay, _retry_after(response.headers.get("Retry-After")))
                        self.next_start = max(self.next_start, loop.time() + min(delay, 3600))
                        if delay > 10:
                            raise SourceError(f"{failure} · 正在等待交易所限频解除")
                except httpx.RequestError as exc:
                    failure = type(exc).__name__
                except ValueError as exc:
                    raise SourceError("交易所返回无效 JSON") from exc
            if attempt < 2:
                await asyncio.sleep(delay)
        raise SourceError(failure)


def _retry_after(value):
    if not value:
        return 2
    try:
        delay = float(value)
        return delay if math.isfinite(delay) and delay > 0 else 2
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            return max(0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 2


def aligned_rows(rows, first, end, parser):
    """Deduplicate equal rows and fail the conflicting timestamp only."""
    found, conflicts = {}, set()
    for row in rows:
        try:
            start = open_time(row[0])
        except (IndexError, ValueError, TypeError):
            continue
        if not first <= start < end:
            continue
        try:
            value = parser(row)
        except (IndexError, KeyError, ValueError, TypeError):
            conflicts.add(start)
            continue
        if value is None:
            continue
        if start in found and found[start] != value:
            conflicts.add(start)
        found[start] = value
    for start in conflicts:
        found.pop(start, None)
    return found, conflicts
