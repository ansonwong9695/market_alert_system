"""FastAPI application and orchestration for the first backend milestone."""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
import secrets
from time import time_ns
import uuid
from typing import Any, Dict, Optional

from fastapi import Body, FastAPI, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.market_data import BinanceMarketData
from backend.notifications import NotificationWorker
from backend.rules import PriceLevelRule, PriceMoveRule, Tick, Trigger, completes_on_trigger
from backend.schemas import CreateRuleRequest, LoginRequest, NotificationTestRequest, UpdateRuleRequest
from backend.settings import Settings
from backend.storage import Database, utc_now


def _rule_dict(row: Any) -> Dict[str, Any]:
    rule = {
        "id": row["id"], "version": row["version"], "name": row["name"],
        "market_id": row["market_id"], "type": row["type"],
        "parameters": json.loads(row["parameters"]), "delivery_mode": row["delivery_mode"],
        "lifecycle": row["lifecycle"], "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
    if rule["lifecycle"] != "active":
        monitor_status, monitor_reason = "idle", None
    else:
        health = runtime.market_data.health.get(rule["market_id"])
        if health is None or health["status"] in ("disconnected", "unavailable"):
            monitor_status = "data_unavailable"
            monitor_reason = health.get("reason") if health else "尚未取得该盘口的行情状态"
        else:
            monitor_status, monitor_reason = "monitoring", health.get("reason") if health["status"] == "stale" else None
            if rule["type"] == "price_move":
                engine = runtime.engines.get(rule["id"])
                if not isinstance(engine, PriceMoveRule) or not engine.warmed_up:
                    monitor_status = "warming_up"
                else:
                    deadlines = engine.cooldown_deadlines
                    now_ms = time_ns() // 1_000_000
                    cooling = [
                        label
                        for direction, label in (("up", "上涨"), ("down", "下跌"))
                        if deadlines.get(direction, 0) > now_ms
                    ]
                    if cooling:
                        if len(cooling) == len(deadlines):
                            monitor_status = "cooling"
                        cooling_reason = f"{'、'.join(cooling)}方向冷却中"
                        monitor_reason = f"{monitor_reason}。{cooling_reason}" if monitor_reason else cooling_reason
    rule["monitor_status"] = monitor_status
    rule["monitor_reason"] = monitor_reason
    return rule


def _parse_decimal(value: Any, field: str, max_scale: int = 12) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a decimal string")
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    sign, digits, exponent = result.as_tuple()
    scale = max(0, -exponent)
    integer_digits = max(0, len(digits) + exponent)
    if scale > max_scale or integer_digits > 18:
        raise ValueError(f"{field} exceeds DECIMAL(30,12)")
    return result


def _validate_parameters(kind: str, params: Any, market: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError("parameters must be an object")
    if kind == "price_level":
        direction = params.get("direction")
        tick_size = Decimal(market["tick_size"])
        if direction in ("up", "down", "any"):
            if set(params) - {"direction", "target_price", "repeat"} or "target_price" not in params:
                raise ValueError("single-price parameters are mutually exclusive")
            repeat = params.get("repeat", False)
            if not isinstance(repeat, bool):
                raise ValueError("repeat must be boolean")
            target = _parse_decimal(params.get("target_price"), "target_price")
            if target <= 0 or target % tick_size != 0:
                raise ValueError("target price must match tick_size")
            return {"direction": direction, "target_price": str(target), "repeat": repeat}
        if direction == "enter_range":
            if set(params) - {"direction", "lower", "upper", "notify_if_inside_on_enable", "repeat"} or not {"direction", "lower", "upper"} <= set(params):
                raise ValueError("range parameters are incomplete or mutually exclusive")
            lower = _parse_decimal(params.get("lower"), "lower")
            upper = _parse_decimal(params.get("upper"), "upper")
            if lower <= 0 or upper <= 0 or lower >= upper or lower % tick_size or upper % tick_size:
                raise ValueError("range must be ordered and match tick_size")
            notify_inside = params.get("notify_if_inside_on_enable", False)
            if not isinstance(notify_inside, bool):
                raise ValueError("notify_if_inside_on_enable must be boolean")
            repeat = params.get("repeat", False)
            if not isinstance(repeat, bool):
                raise ValueError("repeat must be boolean")
            return {"direction": direction, "lower": str(lower), "upper": str(upper),
                    "notify_if_inside_on_enable": notify_inside, "repeat": repeat}
        raise ValueError("unknown price direction")
    if kind == "price_move":
        if set(params) - {"window_seconds", "cooldown_seconds", "up_pct", "down_pct"}:
            raise ValueError("unknown move parameter")
        window = params.get("window_seconds")
        cooldown = params.get("cooldown_seconds", 60)
        if isinstance(window, bool) or not isinstance(window, int) or not 60 <= window <= 3600:
            raise ValueError("invalid window_seconds")
        if isinstance(cooldown, bool) or not isinstance(cooldown, int) or not 0 <= cooldown <= 3600:
            raise ValueError("invalid cooldown_seconds")
        up = _parse_decimal(params["up_pct"], "up_pct", 4) if params.get("up_pct") is not None else None
        down = _parse_decimal(params["down_pct"], "down_pct", 4) if params.get("down_pct") is not None else None
        if up is None and down is None:
            raise ValueError("at least one direction is required")
        if up is not None and not 0 < up <= 1000:
            raise ValueError("invalid up_pct")
        if down is not None and not 0 < down < 100:
            raise ValueError("invalid down_pct")
        return {"window_seconds": window, "cooldown_seconds": cooldown,
                "up_pct": str(up) if up is not None else None,
                "down_pct": str(down) if down is not None else None}
    raise ValueError("unknown rule type")


def _runtime_rule(rule: Dict[str, Any], notify_if_inside_on_enable: bool = False) -> Any:
    params = rule["parameters"]
    if rule["type"] == "price_level":
        return PriceLevelRule(
            rule["id"], rule["market_id"], params["direction"],
            target=Decimal(params["target_price"]) if "target_price" in params else None,
            lower=Decimal(params["lower"]) if "lower" in params else None,
            upper=Decimal(params["upper"]) if "upper" in params else None,
            notify_if_inside_on_enable=(
                notify_if_inside_on_enable and params.get("notify_if_inside_on_enable", False)
            ),
            repeat=params.get("repeat", False),
        )
    return PriceMoveRule(
        rule["id"], rule["market_id"], params["window_seconds"],
        up_pct=Decimal(params["up_pct"]) if params.get("up_pct") is not None else None,
        down_pct=Decimal(params["down_pct"]) if params.get("down_pct") is not None else None,
        cooldown_seconds=params.get("cooldown_seconds", 60),
    )


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings.database_path)
        self.market_data = BinanceMarketData(self.on_tick, self.on_disconnect, settings)
        self.notifications = NotificationWorker(self.db, settings)
        self.rules: Dict[str, Dict[str, Any]] = {}
        self.engines: Dict[str, Any] = {}
        self.market_task: Optional[asyncio.Task] = None
        self.notification_task: Optional[asyncio.Task] = None
        self.health_task: Optional[asyncio.Task] = None
        self.login_failures = defaultdict(deque)
        self.notification_tests = defaultdict(deque)

    async def start(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.db.path)), exist_ok=True)
        await self.db.initialize()
        # SQLite treats a negative LIMIT as unbounded. Load every active rule at startup.
        for row in await self.db.list_rules({"lifecycle": "active"}, limit=-1):
            rule = _rule_dict(row)
            self.rules[rule["id"]] = rule
            self.engines[rule["id"]] = _runtime_rule(rule)
        self.market_task = asyncio.create_task(self.market_data.run(), name="binance-market-data")
        self.notification_task = asyncio.create_task(self.notifications.run(), name="notifications")
        self.health_task = asyncio.create_task(self.refresh_health_status(), name="market-health")

    async def stop(self) -> None:
        self.market_data.stop()
        for task in (self.market_task, self.notification_task, self.health_task):
            if task:
                task.cancel()
        await asyncio.gather(
            *(task for task in (self.market_task, self.notification_task, self.health_task) if task),
            return_exceptions=True,
        )
        await self.notifications.close()

    async def refresh_health_status(self) -> None:
        while True:
            now = datetime.now(timezone.utc)
            for health in self.market_data.health.values():
                if not health["ws_connected"] or not health["last_received_at"]:
                    continue
                received = datetime.fromisoformat(health["last_received_at"].replace("Z", "+00:00"))
                if now - received > timedelta(seconds=10) and health["status"] == "live":
                    health.update(status="stale", reason="该盘口超过 10 秒无新成交")
            await asyncio.sleep(1)

    async def on_tick(self, market_id: str, tick: Tick) -> None:
        for rule_id, rule in list(self.rules.items()):
            if rule["market_id"] != market_id or rule["lifecycle"] != "active":
                continue
            engine = self.engines.get(rule_id)
            if engine is None:
                continue
            results = engine.evaluate(tick)
            triggers = results if isinstance(results, list) else ([results] if results else [])
            for trigger in triggers:
                event_id = f"evt_{uuid.uuid4().hex}"
                occurred_at = datetime.fromtimestamp(trigger.current.traded_at_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
                evidence = _evidence(trigger)
                dedupe_key = f"{rule_id}:{trigger.current.trade_id}:{trigger.direction}"
                committed = await self.db.create_trigger_event(event_id, rule, evidence, occurred_at, dedupe_key)
                if committed:
                    if completes_on_trigger(rule["type"], rule["parameters"]):
                        rule["lifecycle"] = "completed"
                        self.engines.pop(rule_id, None)
                    self.notifications.wake.set()

    async def on_disconnect(self, market_id: str) -> None:
        for rule_id, rule in self.rules.items():
            if rule["market_id"] == market_id and rule["lifecycle"] == "active":
                engine = self.engines.get(rule_id)
                if engine is not None:
                    engine.reset()


def _evidence(trigger: Trigger) -> Dict[str, Any]:
    current = {"trade_id": trigger.current.trade_id, "price": str(trigger.current.price),
               "traded_at": datetime.fromtimestamp(trigger.current.traded_at_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")}
    if trigger.reference is not None:
        reference = {"trade_id": trigger.reference.trade_id, "price": str(trigger.reference.price),
                     "traded_at": datetime.fromtimestamp(trigger.reference.traded_at_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")}
        return {"kind": "price_move", "direction": trigger.direction, "current": current, "reference": reference,
                "observed_pct": str(trigger.observed_pct), "window_seconds": trigger.window_seconds}
    previous = None
    if trigger.previous:
        previous = {"trade_id": trigger.previous.trade_id, "price": str(trigger.previous.price),
                    "traded_at": datetime.fromtimestamp(trigger.previous.traded_at_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")}
    return {"kind": "price_level", "direction": trigger.direction, "current": current, "previous": previous}


runtime = Runtime(Settings())


@asynccontextmanager
async def lifespan(_: FastAPI):
    await runtime.start()
    try:
        yield
    finally:
        await runtime.stop()


app = FastAPI(title="Market Alert System API", version="1.2.0", lifespan=lifespan)


def _error(status: int, code: str, message: str, fields: Optional[Dict[str, str]] = None) -> JSONResponse:
    error: Dict[str, Any] = {"code": code, "message": message, "request_id": f"req_{uuid.uuid4().hex[:12]}"}
    if fields:
        error["fields"] = fields
    return JSONResponse({"error": error}, status_code=status)


@app.exception_handler(RequestValidationError)
async def request_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    if any(error.get("type") == "json_invalid" for error in exc.errors()):
        return _error(400, "invalid_json", "请求体 JSON 解析失败")
    fields = {}
    for error in exc.errors():
        location = [str(item) for item in error.get("loc", ()) if item != "body"]
        if location:
            fields[".".join(location)] = "invalid"
    return _error(422, "invalid_parameters", "请求参数无效", fields or None)


async def _session(request: Request) -> Any:
    token = request.cookies.get("market_session")
    if not token:
        return None
    row = await runtime.db.get_session(token)
    if not row or datetime.now(timezone.utc) >= datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")):
        return None
    return row


async def _authorized(request: Request, write: bool = False) -> Any:
    session = await _session(request)
    if session is None:
        return _error(401, "unauthenticated", "会话失效或未登录")
    if write:
        base = runtime.settings.public_base_url.rstrip("/") or str(request.base_url).rstrip("/")
        if request.headers.get("origin") != base:
            return _error(403, "invalid_origin", "请求来源不匹配")
        if request.headers.get("x-csrf-token") != session["csrf_token"]:
            return _error(403, "invalid_csrf_token", "CSRF 校验失败")
    return session


@app.exception_handler(Exception)
async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
    return _error(500, "internal_error", "服务暂时无法处理请求")


@app.get(
    "/healthz",
    summary="检查服务健康状态",
    description="检查应用进程和 SQLite 数据库是否可用。此接口不要求登录，不返回行情详情。",
    tags=["系统"],
)
async def healthz() -> Any:
    try:
        async with runtime.db.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute("SELECT 1")
            await db.rollback()
        return {"status": "ok"}
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)


@app.post(
    "/v1/session",
    summary="登录并创建会话",
    description="校验用户名和密码，设置 HttpOnly 会话 Cookie，并返回后续写操作所需的 CSRF 令牌。",
    response_description="登录成功后的会话信息和 CSRF 令牌",
    tags=["会话"],
)
async def login(request: Request, response: Response, payload: LoginRequest = Body(...)) -> Any:
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return _error(415, "unsupported_media_type", "请求体必须为 JSON")
    base = runtime.settings.public_base_url.rstrip("/") or str(request.base_url).rstrip("/")
    if request.headers.get("origin") != base:
        return _error(403, "invalid_origin", "请求来源不匹配")
    rate_key = request.client.host if request.client else "unknown"
    now_seconds = datetime.now(timezone.utc).timestamp()
    attempts = runtime.login_failures[rate_key]
    while attempts and now_seconds - attempts[0] >= 60:
        attempts.popleft()
    if len(attempts) >= 5:
        result = _error(429, "rate_limited", "登录失败次数过多")
        result.headers["Retry-After"] = "60"
        return result
    data = payload.model_dump()
    configured_password = runtime.settings.app_password.get_secret_value()
    if (
        not configured_password
        or not isinstance(data.get("username"), str)
        or not isinstance(data.get("password"), str)
        or data["username"] != runtime.settings.app_username
        or data["password"] != configured_password
    ):
        attempts.append(now_seconds)
        return _error(401, "invalid_credentials", "用户名或密码错误")
    attempts.clear()
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    expires = datetime.now(timezone.utc) + timedelta(days=7)
    await runtime.db.save_session(token, data["username"], csrf, expires.isoformat().replace("+00:00", "Z"))
    secure_cookie = runtime.settings.app_env.lower() != "development"
    response.set_cookie("market_session", token, httponly=True, secure=secure_cookie, samesite="lax", max_age=7 * 86400)
    return {"username": data["username"], "csrf_token": csrf, "expires_at": expires.isoformat().replace("+00:00", "Z")}


@app.get(
    "/v1/session",
    summary="查询当前会话",
    description="返回当前登录用户、CSRF 令牌和会话过期时间。",
    tags=["会话"],
)
async def get_session(request: Request) -> Any:
    row = await _authorized(request)
    if isinstance(row, JSONResponse):
        return row
    return {"username": row["username"], "csrf_token": row["csrf_token"], "expires_at": row["expires_at"]}


@app.delete(
    "/v1/session",
    summary="退出登录",
    description="撤销当前会话并清除会话 Cookie。",
    tags=["会话"],
)
async def logout(request: Request, response: Response) -> Any:
    row = await _authorized(request, True)
    if isinstance(row, JSONResponse):
        return row
    await runtime.db.delete_session(request.cookies["market_session"])
    secure_cookie = runtime.settings.app_env.lower() != "development"
    response.delete_cookie("market_session", httponly=True, secure=secure_cookie, samesite="lax")
    response.status_code = 204
    return response


@app.get(
    "/v1/markets",
    summary="查询可用行情盘口",
    description="返回 Binance USDT 线性永续盘口目录及每个盘口的可用性、价格类型和 tick_size。",
    tags=["行情"],
)
async def markets(
    request: Request,
    coin: Optional[str] = Query(None, description="按币种筛选，例如 BTC 或 ETH"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    items = list(runtime.market_data.markets.values())
    if coin:
        items = [item for item in items if item["coin"] == coin.upper()]
    return {"items": items}


@app.get(
    "/v1/markets/{market_id}/price",
    summary="查询盘口最新成交价",
    description="返回指定 Binance USDT 线性永续盘口的最新有效成交价。尚未收到成交时 price、trade_id 和 traded_at 为 null，调用方应结合 status 判断数据是否可用。",
    tags=["行情"],
)
async def latest_price(
    request: Request,
    market_id: str = Path(..., description="盘口 ID，例如 binance:usdm:BTCUSDT"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    market = runtime.market_data.markets.get(market_id)
    if market is None:
        return _error(404, "not_found", "盘口不存在")
    health = runtime.market_data.health.get(market_id)
    if health is None:
        return _error(404, "not_found", "盘口行情状态不存在")
    last_trade = health.get("last_trade") or {}
    return {
        "market_id": market_id,
        "symbol": market["symbol"],
        "price_type": market["price_type"],
        "price": last_trade.get("price"),
        "trade_id": last_trade.get("trade_id"),
        "traded_at": last_trade.get("traded_at"),
        "received_at": health.get("last_received_at"),
        "status": health.get("status"),
        "reason": health.get("reason"),
    }


@app.get(
    "/v1/data-health",
    summary="查询行情健康状态",
    description="返回行情 WebSocket 连接状态、最后成交时间和故障原因。状态优先读取内存中的实时健康信息。",
    tags=["行情"],
)
async def data_health(
    request: Request,
    market_id: Optional[str] = Query(None, description="指定盘口 ID，例如 binance:usdm:BTCUSDT"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    if market_id and market_id not in runtime.market_data.health:
        return _error(404, "not_found", "盘口不存在")
    items = list(runtime.market_data.health.values())
    if market_id:
        items = [item for item in items if item["market_id"] == market_id]
    return {"as_of": utc_now(), "items": items}


@app.get(
    "/v1/rules",
    summary="分页查询规则",
    description="按盘口、规则类型和生命周期状态筛选规则，结果按创建时间倒序返回。急涨急跌规则在冷却期间仍属于 active。",
    tags=["规则"],
)
async def list_rules(
    request: Request,
    market_id: Optional[str] = Query(None, description="按盘口 ID 筛选"),
    type: Optional[str] = Query(None, description="规则类型，可选 price_level 或 price_move"),
    lifecycle: Optional[str] = Query(None, description="规则状态，可选 active、paused 或 completed"),
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    limit: int = Query(20, ge=1, le=100, description="每页条数，范围 1–100"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    if page < 1 or not 1 <= limit <= 100:
        return _error(422, "invalid_parameters", "page/limit 超出范围")
    if type is not None and type not in ("price_level", "price_move"):
        return _error(422, "invalid_parameters", "规则类型无效")
    if lifecycle is not None and lifecycle not in ("active", "paused", "completed"):
        return _error(422, "invalid_parameters", "规则状态无效")
    filters = {"market_id": market_id, "type": type, "lifecycle": lifecycle}
    rows = await runtime.db.list_rules(filters, limit, (page - 1) * limit)
    return {"items": [_rule_dict(row) for row in rows], "page": page, "limit": limit,
            "total": await runtime.db.count_rules(filters)}


@app.post(
    "/v1/rules",
    status_code=201,
    summary="创建规则",
    description="创建到价或急涨急跌规则。规则类型和盘口创建后不可修改，需要变更时请复制新建。",
    response_description="创建后的规则详情",
    tags=["规则"],
)
async def create_rule(
    request: Request,
    response: Response,
    payload: CreateRuleRequest = Body(...),
) -> Any:
    auth = await _authorized(request, True)
    if isinstance(auth, JSONResponse):
        return auth
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return _error(415, "unsupported_media_type", "请求体必须为 JSON")
    data = payload.model_dump()
    market_id = data.get("market_id")
    market = runtime.market_data.markets.get(market_id) if isinstance(market_id, str) else None
    if market is None or market.get("availability") != "supported":
        return _error(422, "invalid_parameters", "盘口不可配置", {"market_id": "market_unavailable"})
    name = str(data.get("name", "")).strip()
    if not name or len(name) > 80:
        return _error(422, "invalid_parameters", "规则名称长度必须为 1–80 字符", {"name": "invalid_length"})
    kind, params = data.get("type"), data.get("parameters", {})
    try:
        params = _validate_parameters(kind, params, market)
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return _error(422, "invalid_parameters", "规则参数无效或不符合盘口 tick_size")
    mode = data.get("delivery_mode", "normal")
    if mode not in ("normal", "ring") or mode == "ring" and not runtime.settings.bark_ring_enabled:
        return _error(422, "invalid_parameters", "所选通知方式未配置")
    now, rule_id = utc_now(), f"rule_{uuid.uuid4().hex}"
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        return _error(422, "invalid_parameters", "enabled 必须为布尔值")
    lifecycle = "active" if enabled else "paused"
    rule = {"id": rule_id, "version": 1, "name": name, "market_id": market_id, "type": kind,
            "parameters": params, "delivery_mode": mode, "lifecycle": lifecycle,
            "created_at": now, "updated_at": now}
    await runtime.db.save_market(market)
    await runtime.db.save_rule(rule)
    runtime.rules[rule_id] = rule
    if lifecycle == "active":
        runtime.engines[rule_id] = _runtime_rule(rule, notify_if_inside_on_enable=True)
    response.headers["Location"] = f"/v1/rules/{rule_id}"
    return _rule_dict({**rule, "parameters": json.dumps(params)})


@app.get(
    "/v1/rules/{rule_id}",
    summary="查询规则详情",
    description="返回规则配置、生命周期和监控状态。急涨急跌的所有已配置方向都在冷却时，monitor_status 为 cooling。",
    tags=["规则"],
)
async def get_rule(
    request: Request,
    rule_id: str = Path(..., description="规则 ID"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    row = await runtime.db.get_rule(rule_id)
    return _rule_dict(row) if row else _error(404, "not_found", "规则不存在")


@app.patch(
    "/v1/rules/{rule_id}",
    summary="修改规则",
    description="使用 version 做乐观并发控制，修改规则名称、通知方式、启用状态或完整参数。",
    response_description="修改后的规则详情",
    tags=["规则"],
)
async def patch_rule(
    request: Request,
    rule_id: str = Path(..., description="规则 ID"),
    payload: UpdateRuleRequest = Body(...),
) -> Any:
    auth = await _authorized(request, True)
    if isinstance(auth, JSONResponse):
        return auth
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return _error(415, "unsupported_media_type", "请求体必须为 JSON")
    changes = payload.model_dump(exclude_unset=True)
    if not any(key in changes for key in ("name", "delivery_mode", "enabled", "parameters")):
        return _error(422, "invalid_parameters", "至少提供一个更新字段")
    current = runtime.rules.get(rule_id)
    if current is None:
        row = await runtime.db.get_rule(rule_id)
        if row is None:
            return _error(404, "not_found", "规则不存在")
        current = _rule_dict(row)
    if changes["version"] != current["version"]:
        return _error(409, "version_conflict", "规则版本已变化")
    if current["lifecycle"] == "completed":
        return _error(409, "state_conflict", "已完成规则不能修改")
    updated = dict(current)
    if "name" in changes:
        if changes["name"] is None:
            return _error(422, "invalid_parameters", "规则名称长度必须为 1–80 字符")
        name = str(changes["name"]).strip()
        if not name or len(name) > 80:
            return _error(422, "invalid_parameters", "规则名称长度必须为 1–80 字符")
        updated["name"] = name
    if "delivery_mode" in changes:
        mode = changes["delivery_mode"]
        if mode not in ("normal", "ring") or mode == "ring" and not runtime.settings.bark_ring_enabled:
            return _error(422, "invalid_parameters", "所选通知方式未配置")
        updated["delivery_mode"] = mode
    if "parameters" in changes:
        market = runtime.market_data.markets.get(updated["market_id"])
        if market is None or market.get("availability") != "supported":
            return _error(422, "invalid_parameters", "盘口不可配置")
        try:
            updated["parameters"] = _validate_parameters(updated["type"], changes["parameters"], market)
        except (KeyError, ValueError, TypeError, InvalidOperation):
            return _error(422, "invalid_parameters", "parameters 与规则类型或 tick_size 不匹配")
    if "enabled" in changes:
        if not isinstance(changes["enabled"], bool):
            return _error(422, "invalid_parameters", "enabled 必须为布尔值")
        updated["lifecycle"] = "active" if changes["enabled"] else "paused"
    updated["version"] += 1
    updated["updated_at"] = utc_now()
    try:
        condition_changed = "parameters" in changes
        lifecycle_changed = updated["lifecycle"] != current["lifecycle"]
        if updated["lifecycle"] != "active":
            engine = None
        elif condition_changed or lifecycle_changed:
            engine = _runtime_rule(updated, notify_if_inside_on_enable=lifecycle_changed or condition_changed)
        else:
            engine = runtime.engines.get(rule_id)
            if engine is None:
                engine = _runtime_rule(updated)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return _error(422, "invalid_parameters", "parameters 与规则类型不匹配")
    if not await runtime.db.save_rule(updated, expected_version=current["version"]):
        if await runtime.db.get_rule(rule_id) is None:
            return _error(404, "not_found", "规则不存在")
        return _error(409, "version_conflict", "规则版本已变化")
    runtime.rules[rule_id] = updated
    if engine is None:
        runtime.engines.pop(rule_id, None)
    else:
        runtime.engines[rule_id] = engine
    return _rule_dict({**updated, "parameters": json.dumps(updated["parameters"])})


@app.delete(
    "/v1/rules/{rule_id}",
    status_code=204,
    response_class=Response,
    summary="删除规则",
    description="软删除规则并停止监控。历史事件和待发通知会保留。需要登录和 CSRF 令牌。",
    response_description="规则已删除",
    responses={
        404: {"description": "规则不存在或已删除"},
        409: {"description": "规则版本已变化，请刷新后重新确认"},
    },
    tags=["规则"],
)
async def delete_rule(
    request: Request,
    rule_id: str = Path(..., description="要删除的规则 ID"),
    version: int = Query(..., ge=1, description="规则列表或详情返回的当前版本"),
) -> Response:
    auth = await _authorized(request, True)
    if isinstance(auth, JSONResponse):
        return auth
    result = await runtime.db.delete_rule(rule_id, version)
    if result == "not_found":
        return _error(404, "not_found", "规则不存在")
    if result == "version_conflict":
        return _error(409, "version_conflict", "规则版本已变化")
    runtime.rules.pop(rule_id, None)
    runtime.engines.pop(rule_id, None)
    return Response(status_code=204)


@app.post(
    "/v1/notifications/test",
    status_code=202,
    summary="发送测试通知",
    description="创建一条测试通知任务并异步投递。接口只返回任务受理结果，最终渠道状态请查询对应事件。",
    response_description="测试通知任务受理结果",
    tags=["通知"],
)
async def test_notification(
    request: Request,
    response: Response,
    payload: NotificationTestRequest = Body(...),
) -> Any:
    auth = await _authorized(request, True)
    if isinstance(auth, JSONResponse):
        return auth
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return _error(415, "unsupported_media_type", "请求体必须为 JSON")
    now_seconds = datetime.now(timezone.utc).timestamp()
    attempts = runtime.notification_tests[auth["username"]]
    while attempts and now_seconds - attempts[0] >= 60:
        attempts.popleft()
    if len(attempts) >= 5:
        result = _error(429, "rate_limited", "通知测试每分钟最多 5 次")
        result.headers["Retry-After"] = str(max(1, int(60 - (now_seconds - attempts[0]))))
        return result
    data = payload.model_dump()
    mode = data.get("mode")
    if mode not in ("normal", "ring", "email"):
        return _error(422, "invalid_parameters", "通知测试模式无效")
    if mode in ("normal", "ring") and not runtime.notifications.bark_configured():
        return _error(422, "invalid_parameters", "Bark 通知未配置")
    if mode == "ring" and not runtime.settings.bark_ring_enabled:
        return _error(422, "invalid_parameters", "响铃通知未配置")
    if mode == "email" and not runtime.notifications.email_configured():
        return _error(422, "invalid_parameters", "邮件通知未配置")
    event_id = f"evt_test_{uuid.uuid4().hex}"
    attempts.append(now_seconds)
    await runtime.db.save_test_event(event_id, mode, "通知测试")
    runtime.notifications.wake.set()
    response.headers["Location"] = f"/v1/events/{event_id}"
    return {"event_id": event_id, "status": "pending"}


def _event_json(row: Any, detail: bool = False) -> Dict[str, Any]:
    delivery = {"mode": row["mode"], "final_channel": row["final_channel"],
                "fallback_triggered": bool(row["fallback_triggered"]), "status": row["status"],
                "attempt_count": row["attempt_count"], "last_attempt_at": row["last_attempt_at"],
                "accepted_at": row["accepted_at"], "error_code": row["error_code"]}
    result = {"id": row["id"], "kind": row["kind"], "rule_id": row["rule_id"], "market_id": row["market_id"],
              "title": row["title"], "occurred_at": row["occurred_at"], "created_at": row["created_at"], "delivery": delivery}
    if detail:
        result["rule_snapshot"] = json.loads(row["rule_snapshot"]) if row["rule_snapshot"] else None
        result["evidence"] = json.loads(row["evidence"]) if row["evidence"] else None
    return result


@app.get(
    "/v1/events",
    summary="分页查询事件",
    description="查询行情触发事件和通知测试事件，并返回通知投递状态。",
    tags=["事件"],
)
async def list_events(
    request: Request,
    kind: Optional[str] = Query(None, description="事件类型，可选 market_trigger 或 notification_test"),
    market_id: Optional[str] = Query(None, description="按盘口 ID 筛选"),
    rule_id: Optional[str] = Query(None, description="按规则 ID 筛选"),
    delivery_status: Optional[str] = Query(None, description="通知状态，可选 pending、sending、channel_accepted、failed 或 expired"),
    from_: Optional[str] = Query(default=None, alias="from", description="事件时间起点，UTC RFC 3339，含边界"),
    to: Optional[str] = Query(None, description="事件时间终点，UTC RFC 3339，不含边界"),
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    limit: int = Query(20, ge=1, le=100, description="每页条数，范围 1–100"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    if page < 1 or not 1 <= limit <= 100:
        return _error(422, "invalid_parameters", "page/limit 超出范围")
    if kind is not None and kind not in ("market_trigger", "notification_test"):
        return _error(422, "invalid_parameters", "事件类型无效")
    if delivery_status is not None and delivery_status not in ("pending", "sending", "channel_accepted", "failed", "expired"):
        return _error(422, "invalid_parameters", "投递状态无效")
    try:
        parsed_from = datetime.fromisoformat(from_.replace("Z", "+00:00")) if from_ else None
        parsed_to = datetime.fromisoformat(to.replace("Z", "+00:00")) if to else None
        if any(parsed is not None and parsed.tzinfo is None for parsed in (parsed_from, parsed_to)):
            raise ValueError("timestamp timezone required")
        if parsed_from is not None and parsed_to is not None and parsed_from >= parsed_to:
            raise ValueError("invalid range")
        from_ = parsed_from.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z") if parsed_from else None
        to = parsed_to.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z") if parsed_to else None
    except ValueError:
        return _error(422, "invalid_parameters", "事件时间范围无效")
    filters = {"kind": kind, "market_id": market_id, "rule_id": rule_id,
               "delivery_status": delivery_status, "from": from_, "to": to}
    rows = await runtime.db.list_events(filters, limit, (page - 1) * limit)
    return {"items": [_event_json(row) for row in rows], "page": page, "limit": limit,
            "total": await runtime.db.count_events(filters)}


@app.get(
    "/v1/events/{event_id}",
    summary="查询事件详情",
    description="返回不可变的规则快照、触发证据和 Bark/邮件投递状态。",
    tags=["事件"],
)
async def get_event(
    request: Request,
    event_id: str = Path(..., description="事件 ID"),
) -> Any:
    auth = await _authorized(request)
    if isinstance(auth, JSONResponse):
        return auth
    row = await runtime.db.get_event(event_id)
    return _event_json(row, True) if row else _error(404, "not_found", "事件不存在")
