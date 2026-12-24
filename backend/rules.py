"""Deterministic rule evaluation, independent from network and persistence."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Deque, List, Optional, Set


def completes_on_trigger(rule_type: str, parameters: dict[str, Any]) -> bool:
    return rule_type == "price_level" and not parameters.get("repeat", False)


@dataclass(frozen=True)
class Tick:
    trade_id: str
    price: Decimal
    traded_at_ms: int


@dataclass(frozen=True)
class Trigger:
    rule_id: str
    market_id: str
    direction: str
    current: Tick
    previous: Optional[Tick] = None
    reference: Optional[Tick] = None
    observed_pct: Optional[Decimal] = None
    window_seconds: Optional[int] = None


class PriceLevelRule:
    def __init__(
        self,
        rule_id: str,
        market_id: str,
        direction: str,
        target: Optional[Decimal] = None,
        lower: Optional[Decimal] = None,
        upper: Optional[Decimal] = None,
        notify_if_inside_on_enable: bool = False,
        repeat: bool = False,
    ) -> None:
        self.rule_id = rule_id
        self.market_id = market_id
        self.direction = direction
        self.target = target
        self.lower = lower
        self.upper = upper
        self.previous: Optional[Tick] = None
        self.notify_if_inside_on_enable = notify_if_inside_on_enable
        self.repeat = repeat
        self._inside_check_pending = notify_if_inside_on_enable
        self._seen: Set[str] = set()

    def reset(self) -> None:
        self.previous = None
        self._inside_check_pending = False
        self._seen.clear()

    def evaluate(self, tick: Tick) -> Optional[Trigger]:
        if tick.trade_id in self._seen:
            return None
        if self.previous and tick.traded_at_ms < self.previous.traded_at_ms:
            return None
        self._seen.add(tick.trade_id)

        if self.direction == "enter_range":
            inside = self.lower <= tick.price <= self.upper
            if self._inside_check_pending:
                self._inside_check_pending = False
                if inside:
                    self.previous = tick
                    return Trigger(self.rule_id, self.market_id, "enter_range", tick)
            elif self.previous is not None:
                was_outside = not self.lower <= self.previous.price <= self.upper
                if was_outside and inside:
                    event = Trigger(
                        self.rule_id, self.market_id, "enter_range", tick, self.previous
                    )
                    self.previous = tick
                    return event
            self.previous = tick
            return None

        if self.previous is None:
            self.previous = tick
            return None
        crossed_up = self.previous.price < self.target <= tick.price
        crossed_down = self.previous.price > self.target >= tick.price
        crossed_any = self.direction == "any" and (crossed_up or crossed_down)
        crossed_up = self.direction == "up" and crossed_up
        crossed_down = self.direction == "down" and crossed_down
        previous = self.previous
        self.previous = tick
        if crossed_up or crossed_down or crossed_any:
            return Trigger(self.rule_id, self.market_id, self.direction, tick, previous)
        return None


@dataclass
class _Bucket:
    second: int
    low: Tick
    high: Tick


class PriceMoveRule:
    def __init__(
        self,
        rule_id: str,
        market_id: str,
        window_seconds: int,
        up_pct: Optional[Decimal] = None,
        down_pct: Optional[Decimal] = None,
        cooldown_seconds: int = 60,
    ) -> None:
        self.rule_id = rule_id
        self.market_id = market_id
        self.window_seconds = window_seconds
        self.up_pct = up_pct
        self.down_pct = down_pct
        self.cooldown_seconds = cooldown_seconds
        self._buckets: Deque[_Bucket] = deque()
        self._low_queue: Deque[_Bucket] = deque()
        self._high_queue: Deque[_Bucket] = deque()
        self._last_trade_id: Optional[str] = None
        self._last_timestamp = -1
        self._up_anchor = 0
        self._down_anchor = 0
        self._up_cooldown_until = 0
        self._down_cooldown_until = 0

    @property
    def warmed_up(self) -> bool:
        if not self._buckets:
            return False
        current_second = self._buckets[-1].second
        return self._buckets[0].second <= current_second - self.window_seconds + 10

    @property
    def cooldown_deadlines(self) -> dict[str, int]:
        return {
            direction: deadline
            for direction, threshold, deadline in (
                ("up", self.up_pct, self._up_cooldown_until),
                ("down", self.down_pct, self._down_cooldown_until),
            )
            if threshold is not None
        }

    def reset(self) -> None:
        self._buckets.clear()
        self._low_queue.clear()
        self._high_queue.clear()
        self._last_trade_id = None
        self._last_timestamp = -1
        self._up_anchor = 0
        self._down_anchor = 0
        self._up_cooldown_until = 0
        self._down_cooldown_until = 0

    def evaluate(self, tick: Tick) -> List[Trigger]:
        if tick.trade_id == self._last_trade_id or tick.traded_at_ms < self._last_timestamp:
            return []
        self._last_trade_id = tick.trade_id
        self._last_timestamp = tick.traded_at_ms
        second = tick.traded_at_ms // 1000

        if not self._buckets or self._buckets[-1].second != second:
            bucket = _Bucket(second, tick, tick)
            self._buckets.append(bucket)
            while self._low_queue and self._low_queue[-1].low.price >= tick.price:
                self._low_queue.pop()
            self._low_queue.append(bucket)
            while self._high_queue and self._high_queue[-1].high.price <= tick.price:
                self._high_queue.pop()
            self._high_queue.append(bucket)
        else:
            bucket = self._buckets[-1]
            if tick.price < bucket.low.price:
                bucket.low = tick
                while self._low_queue and self._low_queue[-1] is bucket:
                    self._low_queue.pop()
                while self._low_queue and self._low_queue[-1].low.price >= tick.price:
                    self._low_queue.pop()
                self._low_queue.append(bucket)
            if tick.price > bucket.high.price:
                bucket.high = tick
                while self._high_queue and self._high_queue[-1] is bucket:
                    self._high_queue.pop()
                while self._high_queue and self._high_queue[-1].high.price <= tick.price:
                    self._high_queue.pop()
                self._high_queue.append(bucket)

        window_start = second - self.window_seconds + 1
        while self._buckets and self._buckets[0].second < window_start:
            old = self._buckets.popleft()
            if self._low_queue and self._low_queue[0] is old:
                self._low_queue.popleft()
            if self._high_queue and self._high_queue[0] is old:
                self._high_queue.popleft()
        if not self.warmed_up:
            return []

        output: List[Trigger] = []
        low_bucket = next(
            (bucket for bucket in self._low_queue if bucket.second >= max(window_start, self._up_anchor)), None
        )
        high_bucket = next(
            (bucket for bucket in self._high_queue if bucket.second >= max(window_start, self._down_anchor)), None
        )
        if self.up_pct is not None and low_bucket and tick.traded_at_ms >= self._up_cooldown_until:
            observed = (tick.price / low_bucket.low.price - Decimal(1)) * Decimal(100)
            if observed >= self.up_pct:
                output.append(Trigger(
                    self.rule_id, self.market_id, "up", tick,
                    reference=low_bucket.low, observed_pct=observed,
                    window_seconds=self.window_seconds,
                ))
                self._up_anchor = second + 1
                self._up_cooldown_until = tick.traded_at_ms + self.cooldown_seconds * 1000
        if self.down_pct is not None and high_bucket and tick.traded_at_ms >= self._down_cooldown_until:
            observed = (Decimal(1) - tick.price / high_bucket.high.price) * Decimal(100)
            if observed >= self.down_pct:
                output.append(Trigger(
                    self.rule_id, self.market_id, "down", tick,
                    reference=high_bucket.high, observed_pct=observed,
                    window_seconds=self.window_seconds,
                ))
                self._down_anchor = second + 1
                self._down_cooldown_until = tick.traded_at_ms + self.cooldown_seconds * 1000
        return output
