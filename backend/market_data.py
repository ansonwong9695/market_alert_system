"""Binance USD-M exchange catalog and aggregate-trade stream adapter."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Awaitable, Callable, Dict
from urllib.parse import quote

import orjson
from websockets.asyncio.client import connect

from backend.rules import Tick
from backend.settings import Settings


COINS = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "DOGE": "DOGEUSDT", "SOL": "SOLUSDT", "BNB": "BNBUSDT"}
BASE_URL = "https://fapi.binance.com"
WS_URL = "wss://fstream.binance.com/market/stream"


class BinanceMarketData:
    def __init__(
        self,
        on_tick: Callable[[str, Tick], Awaitable[None]],
        on_disconnect: Callable[[str], Awaitable[None]],
        settings: Settings,
    ) -> None:
        self.on_tick = on_tick
        self.on_disconnect = on_disconnect
        self.settings = settings
        self.markets: Dict[str, Dict[str, Any]] = {}
        self.health: Dict[str, Dict[str, Any]] = {}
        self._stopping = asyncio.Event()
        for coin, symbol in COINS.items():
            market_id = f"binance:usdm:{symbol}"
            self.markets[market_id] = {
                "id": market_id, "coin": coin, "symbol": symbol, "exchange": "binance",
                "contract_type": "usdt_perpetual", "price_type": "last_trade",
                "availability": "unavailable", "tick_size": None,
                "reason": "等待 Binance 交易品种目录校验",
            }
            self.health[market_id] = {
                "market_id": market_id, "status": "unavailable", "ws_connected": False,
                "last_trade": None, "last_received_at": None, "last_gap_at": None,
                "reason": "等待 Binance 交易品种目录校验",
            }

    async def refresh_markets(self) -> None:
        async with self.settings.http_client(BASE_URL, timeout=8) as client:
            response = await client.get(f"{BASE_URL}/fapi/v1/exchangeInfo")
            response.raise_for_status()
        listed = {row["symbol"]: row for row in response.json().get("symbols", [])}
        for coin, symbol in COINS.items():
            market_id = f"binance:usdm:{symbol}"
            item = listed.get(symbol)
            reason = None
            tick_size = None
            supported = bool(
                item
                and item.get("contractType") == "PERPETUAL"
                and item.get("quoteAsset") == "USDT"
                and item.get("status") == "TRADING"
            )
            if supported:
                price_filter = next((f for f in item["filters"] if f.get("filterType") == "PRICE_FILTER"), None)
                try:
                    tick_size = Decimal(price_filter["tickSize"]) if price_filter else None
                    supported = tick_size is not None and tick_size > 0
                except (KeyError, InvalidOperation):
                    supported = False
                if not supported:
                    reason = "Binance 盘口缺少有效 PRICE_FILTER.tickSize"
            else:
                reason = "Binance 当前未提供可交易的 USDT 永续盘口"
            self.markets[market_id] = {
                "id": market_id, "coin": coin, "symbol": symbol, "exchange": "binance",
                "contract_type": "usdt_perpetual", "price_type": "last_trade",
                "availability": "supported" if supported else "unavailable",
                "tick_size": str(tick_size) if tick_size is not None else None,
                "reason": reason,
            }
            health = self.health[market_id]
            if supported:
                if health["status"] == "unavailable":
                    health.update(status="disconnected", reason="等待 Binance WebSocket 连接")
            else:
                health.update(status="unavailable", reason=reason, ws_connected=False)

    async def run(self) -> None:
        while not self._stopping.is_set():
            phase = "market catalog"
            try:
                await self.refresh_markets()
                symbols = [m["symbol"].lower() for m in self.markets.values() if m["availability"] == "supported"]
                if not symbols:
                    await asyncio.wait_for(self._stopping.wait(), timeout=30)
                    continue
                streams = "/".join(f"{symbol}@aggTrade" for symbol in symbols)
                phase = "WebSocket"
                async with connect(
                    f"{WS_URL}?streams={quote(streams, safe='@/')}",
                    ping_interval=20, ping_timeout=20, proxy=self.settings.websocket_proxy(WS_URL),
                ) as ws:
                    connected_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    for market in self.markets.values():
                        if market["availability"] == "supported":
                            self.health[market["id"]].update(
                                status="live", ws_connected=True, last_received_at=connected_at, reason=None
                            )
                    async for raw in ws:
                        envelope = orjson.loads(raw)
                        data = envelope.get("data", envelope)
                        if data.get("e") != "aggTrade":
                            continue
                        market_id = f"binance:usdm:{data['s']}"
                        try:
                            tick = Tick(str(data["a"]), Decimal(data["p"]), int(data["T"]))
                        except (KeyError, ValueError, InvalidOperation):
                            continue
                        received_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                        current = self.health.get(market_id)
                        if current is not None:
                            current.update(status="live", ws_connected=True, last_trade={
                                "trade_id": tick.trade_id, "price": str(tick.price),
                                "traded_at": datetime.fromtimestamp(tick.traded_at_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z"),
                            }, last_received_at=received_at, reason=None)
                        await self.on_tick(market_id, tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                    failure_reason = f"Binance {phase} connection timed out"
                else:
                    failure_reason = f"Binance {phase} failed: {type(exc).__name__}"
                for market_id, health in self.health.items():
                    availability = self.markets[market_id]["availability"]
                    health.update(
                        status="disconnected" if availability == "supported" else "unavailable",
                        ws_connected=False,
                        last_gap_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                        reason=failure_reason,
                    )
                    if availability == "supported":
                        await self.on_disconnect(market_id)
                try:
                    await asyncio.wait_for(self._stopping.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass

    def stop(self) -> None:
        self._stopping.set()
