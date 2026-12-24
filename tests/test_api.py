import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import httpx

from backend.main import app, runtime
from backend.rules import Tick
from backend.storage import Database, utc_now


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.original_database = runtime.db
        self.original_markets = runtime.market_data.markets
        self.original_health = runtime.market_data.health
        self.original_rules = runtime.rules
        self.original_engines = runtime.engines
        runtime.db = Database(self.path)
        runtime.market_data.markets = {
            "binance:usdm:BTCUSDT": {
                "id": "binance:usdm:BTCUSDT", "coin": "BTC", "symbol": "BTCUSDT",
                "exchange": "binance", "contract_type": "usdt_perpetual", "price_type": "last_trade",
                "availability": "supported", "tick_size": "0.1", "reason": None,
            }
        }
        runtime.market_data.health = {}
        runtime.rules = {}
        runtime.engines = {}
        await runtime.db.initialize()
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        await runtime.db.save_session("test-session", "admin", "csrf-test", expires_at)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
            cookies={"market_session": "test-session"},
        )
        self.headers = {
            "x-csrf-token": "csrf-test", "content-type": "application/json", "origin": "http://testserver"
        }

    async def asyncTearDown(self):
        await self.client.aclose()
        await runtime.notifications.close()
        runtime.db = self.original_database
        runtime.market_data.markets = self.original_markets
        runtime.market_data.health = self.original_health
        runtime.rules = self.original_rules
        runtime.engines = self.original_engines
        for suffix in ("", "-shm", "-wal"):
            try:
                os.remove(self.path + suffix)
            except FileNotFoundError:
                pass

    async def test_rule_list_supports_standard_pagination_and_rule_shape(self):
        response = await self.client.get("/v1/rules?page=1&limit=20")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": [], "page": 1, "limit": 20, "total": 0})

    async def test_latest_price_returns_last_trade_and_health_state(self):
        runtime.market_data.health["binance:usdm:BTCUSDT"] = {
            "market_id": "binance:usdm:BTCUSDT", "status": "live", "ws_connected": True,
            "last_trade": {"trade_id": "123", "price": "100.10", "traded_at": "2026-12-23T01:02:03Z"},
            "last_received_at": "2026-12-23T01:02:03.100Z", "last_gap_at": None, "reason": None,
        }
        response = await self.client.get("/v1/markets/binance:usdm:BTCUSDT/price")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "market_id": "binance:usdm:BTCUSDT", "symbol": "BTCUSDT", "price_type": "last_trade",
            "price": "100.10", "trade_id": "123", "traded_at": "2026-12-23T01:02:03Z",
            "received_at": "2026-12-23T01:02:03.100Z", "status": "live", "reason": None,
        })

    async def test_latest_price_returns_null_price_before_first_trade(self):
        runtime.market_data.health["binance:usdm:BTCUSDT"] = {
            "market_id": "binance:usdm:BTCUSDT", "status": "disconnected", "ws_connected": False,
            "last_trade": None, "last_received_at": None, "last_gap_at": None, "reason": "等待行情",
        }
        response = await self.client.get("/v1/markets/binance:usdm:BTCUSDT/price")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["price"])
        self.assertEqual(response.json()["status"], "disconnected")

    async def test_latest_price_rejects_unknown_market(self):
        response = await self.client.get("/v1/markets/binance:usdm:UNKNOWN/price")
        self.assertEqual(response.status_code, 404)

    async def test_login_openapi_documents_username_and_password_json_body(self):
        operation = app.openapi()["paths"]["/v1/session"]["post"]
        request_body = operation["requestBody"]
        self.assertTrue(request_body["required"])
        schema = request_body["content"]["application/json"]["schema"]
        schema = app.openapi()["components"]["schemas"][schema["$ref"].split("/")[-1]]
        self.assertEqual(schema["required"], ["username", "password"])
        self.assertEqual(schema["properties"]["username"]["type"], "string")
        self.assertEqual(schema["properties"]["password"]["format"], "password")

    async def test_all_json_write_endpoints_document_request_models(self):
        schema = app.openapi()["paths"]
        expected = {
            ("/v1/session", "post", "LoginRequest"),
            ("/v1/rules", "post", "CreateRuleRequest"),
            ("/v1/rules/{rule_id}", "patch", "UpdateRuleRequest"),
            ("/v1/notifications/test", "post", "NotificationTestRequest"),
        }
        for path, method, model in expected:
            request_body = schema[path][method]["requestBody"]
            reference = request_body["content"]["application/json"]["schema"]["$ref"]
            self.assertEqual(reference, f"#/components/schemas/{model}")

    async def test_openapi_documents_operation_and_parameter_descriptions(self):
        schema = app.openapi()
        for path, operations in schema["paths"].items():
            for method, operation in operations.items():
                if method not in {"get", "post", "patch", "delete"}:
                    continue
                self.assertTrue(operation.get("summary"), f"missing summary for {method} {path}")
                self.assertTrue(operation.get("description"), f"missing description for {method} {path}")
                for parameter in operation.get("parameters", []):
                    self.assertTrue(parameter.get("description"), f"missing description for {method} {path} {parameter['name']}")

        models = schema["components"]["schemas"]
        for model_name in ("LoginRequest", "CreateRuleRequest", "UpdateRuleRequest", "NotificationTestRequest"):
            for field_name, field in models[model_name].get("properties", {}).items():
                self.assertTrue(field.get("description"), f"missing description for {model_name}.{field_name}")

    async def test_rule_response_includes_monitor_fields(self):
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100"},
        })
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["monitor_status"], "data_unavailable")
        self.assertIn("monitor_reason", created.json())

    async def test_price_move_reports_cooldown_without_completing_rule(self):
        market_id = "binance:usdm:BTCUSDT"
        runtime.market_data.health[market_id] = {"status": "live"}
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC move", "market_id": market_id, "type": "price_move",
            "parameters": {"window_seconds": 60, "up_pct": "5", "down_pct": "5", "cooldown_seconds": 60},
        })
        self.assertEqual(created.status_code, 201)
        path = f"/v1/rules/{created.json()['id']}"
        for second in range(100, 160):
            await runtime.on_tick(market_id, Tick(str(second), Decimal("100"), second * 1000))
        await runtime.on_tick(market_id, Tick("rise", Decimal("110"), 160_000))
        with patch("backend.main.time_ns", return_value=160_000_000_000):
            result = (await self.client.get(path)).json()
        self.assertEqual(result["lifecycle"], "active")
        self.assertEqual(result["monitor_status"], "monitoring")
        self.assertIn("上涨", result["monitor_reason"])

        await runtime.on_tick(market_id, Tick("fall", Decimal("98"), 161_000))
        with patch("backend.main.time_ns", return_value=161_000_000_000):
            result = (await self.client.get(path)).json()
        self.assertEqual(result["monitor_status"], "cooling")
        self.assertIn("上涨、下跌", result["monitor_reason"])
        with patch("backend.main.time_ns", return_value=221_000_000_000):
            result = (await self.client.get(path)).json()
        self.assertEqual(result["monitor_status"], "monitoring")
        self.assertIsNone(result["monitor_reason"])

    async def test_price_level_repeat_option_is_preserved(self):
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC repeating up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100", "repeat": True},
        })
        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.json()["parameters"]["repeat"])

    async def test_price_level_any_direction_is_accepted(self):
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC touch", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "any", "target_price": "100"},
        })
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["parameters"]["direction"], "any")

    async def test_local_login_sets_non_secure_cookie_and_requires_origin(self):
        old_environment = os.environ.get("APP_ENV")
        old_password = os.environ.get("APP_PASSWORD")
        os.environ["APP_ENV"] = "development"
        os.environ["APP_PASSWORD"] = "local-test-password"
        try:
            response = await self.client.post(
                "/v1/session", headers={"origin": "http://testserver", "content-type": "application/json"},
                json={"username": "admin", "password": "local-test-password"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("httponly", response.headers["set-cookie"].lower())
            self.assertNotIn("secure", response.headers["set-cookie"].lower())
            rejected = await self.client.post(
                "/v1/session", headers={"content-type": "application/json"},
                json={"username": "admin", "password": "local-test-password"},
            )
            self.assertEqual(rejected.status_code, 403)
        finally:
            if old_environment is None:
                os.environ.pop("APP_ENV", None)
            else:
                os.environ["APP_ENV"] = old_environment
            if old_password is None:
                os.environ.pop("APP_PASSWORD", None)
            else:
                os.environ["APP_PASSWORD"] = old_password

    async def test_healthz_checks_sqlite_read_and_write_access(self):
        response = await self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    async def test_email_test_uses_complete_smtp_configuration(self):
        settings = {
            "SMTP_HOST": "smtp.example.com", "SMTP_PORT": "587", "SMTP_SECURE": "false",
            "SMTP_USER": "sender@example.com", "SMTP_PASS": "test-authorization-code",
            "MAIL_FROM": "sender@example.com", "MAIL_TO": "recipient@example.com",
        }
        with patch.dict(os.environ, settings, clear=True), patch.dict(runtime.notification_tests, {}, clear=True):
            response = await self.client.post(
                "/v1/notifications/test", headers=self.headers, json={"mode": "email"}
            )
        self.assertEqual(response.status_code, 202)
        stored = await runtime.db.get_event(response.json()["event_id"])
        self.assertEqual(stored["mode"], "email")
        self.assertEqual(stored["status"], "pending")

    async def test_email_test_rejects_incomplete_smtp_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            response = await self.client.post(
                "/v1/notifications/test", headers=self.headers, json={"mode": "email"}
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(await runtime.db.event_count(), 0)

    async def test_bark_test_rejects_missing_device_key(self):
        with patch.dict(os.environ, {"BARK_SERVER_URL": "https://api.day.app", "BARK_DEVICE_KEY": ""}, clear=True):
            response = await self.client.post(
                "/v1/notifications/test", headers=self.headers, json={"mode": "normal"}
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(await runtime.db.event_count(), 0)

    async def test_create_rule_rejects_price_off_tick_size(self):
        response = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100.01"},
        })
        self.assertEqual(response.status_code, 422)

    async def test_delete_rule_requires_authorization_and_current_version(self):
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100"},
        })
        self.assertEqual(created.status_code, 201)
        rule = created.json()
        path = f"/v1/rules/{rule['id']}"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as anonymous:
            response = await anonymous.delete(path, headers=self.headers, params={"version": rule["version"]})
        self.assertEqual(response.status_code, 401)
        response = await self.client.delete(path, headers={"origin": "http://testserver"}, params={"version": 1})
        self.assertEqual(response.status_code, 403)
        self.assertEqual((await self.client.delete(path, headers=self.headers)).status_code, 422)
        stale = await self.client.delete(path, headers=self.headers, params={"version": rule["version"] + 1})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["error"]["code"], "version_conflict")
        self.assertIn(rule["id"], runtime.engines)

        deleted = await self.client.delete(path, headers=self.headers, params={"version": rule["version"]})
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(deleted.content, b"")
        self.assertNotIn(rule["id"], runtime.rules)
        self.assertNotIn(rule["id"], runtime.engines)
        self.assertEqual((await self.client.get(path)).status_code, 404)
        self.assertEqual(
            (await self.client.patch(path, headers=self.headers, json={"version": 2, "enabled": True})).status_code,
            404,
        )
        self.assertEqual(
            (await self.client.delete(path, headers=self.headers, params={"version": rule["version"]})).status_code,
            404,
        )
        listing = await self.client.get("/v1/rules", params={"lifecycle": "active", "limit": 1})
        self.assertEqual(listing.json(), {"items": [], "page": 1, "limit": 1, "total": 0})
        await runtime.on_tick(rule["market_id"], Tick("1", Decimal("99"), 1_000))
        await runtime.on_tick(rule["market_id"], Tick("2", Decimal("100"), 2_000))
        self.assertEqual(await runtime.db.event_count(), 0)

    async def test_create_paused_rule_and_resume_with_version(self):
        response = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100.0"}, "enabled": False,
        })
        self.assertEqual(response.status_code, 201)
        rule = response.json()
        self.assertEqual(rule["lifecycle"], "paused")
        resumed = await self.client.patch(
            f"/v1/rules/{rule['id']}", headers=self.headers, json={"version": 1, "enabled": True}
        )
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(resumed.json()["version"], 2)
        self.assertEqual(resumed.json()["lifecycle"], "active")

    async def test_patch_rejects_invalid_parameters_atomically(self):
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100"},
        })
        rule = created.json()
        response = await self.client.patch(
            f"/v1/rules/{rule['id']}", headers=self.headers,
            json={"version": 1, "parameters": {"direction": "sideways"}},
        )
        self.assertEqual(response.status_code, 422)
        stored = await runtime.db.get_rule(rule["id"])
        self.assertEqual(stored["version"], 1)

    async def test_name_only_patch_preserves_runtime_baseline(self):
        created = await self.client.post("/v1/rules", headers=self.headers, json={
            "name": "BTC up", "market_id": "binance:usdm:BTCUSDT", "type": "price_level",
            "parameters": {"direction": "up", "target_price": "100"},
        })
        rule = created.json()
        engine = runtime.engines[rule["id"]]
        response = await self.client.patch(
            f"/v1/rules/{rule['id']}", headers=self.headers,
            json={"version": 1, "name": "Renamed BTC rule"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIs(runtime.engines[rule["id"]], engine)


if __name__ == "__main__":
    unittest.main()
