import httpx
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from backend.main import Runtime, app
from backend.settings import Settings


class CvdApiTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = Runtime(Settings(
            _env_file=None, database_path=folder.name + "/test.db", app_env="development",
            app_password="test", public_base_url="http://test", cvd_mode="observe",
        ))
        runtime_patch = patch("backend.main.runtime", self.runtime)
        runtime_patch.start()
        self.addCleanup(runtime_patch.stop)
        await self.runtime.db.initialize()
        self.addAsyncCleanup(self.runtime.notifications.close)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        response = await self.client.post("/v1/session", headers={"Origin": "http://test"},
                                          json={"username": "admin", "password": "test"})
        self.headers = {"Origin": "http://test", "X-CSRF-Token": response.json()["csrf_token"]}
        self.market = "binance:usdm:BTCUSDT"
        self.payload = {
            "type": "cvd_divergence", "market_id": self.market, "name": " BTC 底背离 ",
            "parameters": {"interval": "15m", "direction": "bottom",
                           "coverage_id": "bn_okx_bybit_usdt_perp_coin_v1"},
        }

    async def test_status_and_rule_management(self):
        status = await self.client.get("/v1/cvd/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(len(status.json()["items"]), 15)
        self.assertEqual((await self.client.post("/v1/rules", json=self.payload, headers=self.headers)).status_code, 422)
        self.runtime.cvd.catalog["BTC"] = {"binance": None, "okx": None, "bybit": None}
        response = await self.client.post("/v1/rules", json=self.payload, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.text)
        rule = response.json()
        self.assertNotIn(rule["id"], self.runtime.engines)
        self.assertIn("仅观察", rule["monitor_reason"])
        path = response.headers["Location"]
        listing = (await self.client.get("/v1/rules?type=cvd_divergence")).json()
        self.assertEqual(listing["total"], 1)
        self.assertEqual((await self.client.get(path)).json(), rule)
        self.assertEqual((await self.client.patch(path, json={"version": 1, "enabled": False})).status_code, 403)
        paused = await self.client.patch(path, json={"version": 1, "enabled": False}, headers=self.headers)
        self.assertEqual(paused.json()["lifecycle"], "paused")
        self.assertEqual((await self.client.delete(path + "?version=1", headers=self.headers)).status_code, 409)
        self.assertEqual((await self.client.delete(path + "?version=2", headers=self.headers)).status_code, 204)
        self.assertEqual((await self.client.get(path)).status_code, 404)

    async def test_strict_parameters_and_unknown_market(self):
        self.assertEqual((await self.client.get("/v1/cvd/status?market_id=unknown")).status_code, 404)
        self.runtime.cvd.catalog["BTC"] = {"binance": None, "okx": None, "bybit": None}
        self.payload["parameters"]["interval"] = "4h"
        result = await self.client.post("/v1/rules", json=self.payload, headers=self.headers)
        self.assertEqual(result.json()["error"]["fields"]["parameters.interval"], "unsupported_interval")
        self.payload["parameters"].update(interval="15m", extra=True)
        self.assertEqual((await self.client.post("/v1/rules", json=self.payload, headers=self.headers)).status_code, 422)

    async def test_legacy_link_and_status_schema(self):
        response = await self.client.get("/events/evt_example", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "http://test/#event=evt_example")
        schema = app.openapi()
        self.assertTrue(schema["paths"]["/v1/cvd/status"]["get"]["responses"]["503"])
        source_schema = schema["components"]["schemas"]["CvdStatus"]["properties"]["sources"]
        self.assertEqual((source_schema["minItems"], source_schema["maxItems"]), (3, 3))

    async def test_status_reports_verified_backfill_by_source_and_period(self):
        from dataclasses import replace

        from backend.cvd.contracts import BAR_MS
        from backend.cvd.divergence import timestamp
        from test_cvd_bars import fixture

        service = self.runtime.cvd
        service.periods = ("15m", "1h", "4h")
        service.catalog["BTC"] = {"binance": None, "okx": None, "bybit": None}
        service.clock = lambda: 17 * BAR_MS
        path = "/v1/cvd/status?market_id=" + self.market
        initial = (await self.client.get(path)).json()
        self.assertTrue(all(source["backfill"] is None for item in initial["items"] for source in item["sources"]))
        await service.refresh("BTC")
        empty = (await self.client.get(path)).json()
        self.assertTrue(all(source["backfill"]["percent"] == 0 for item in empty["items"] for source in item["sources"]))

        data = fixture()
        await service.store.save_bars([
            replace(data[2], quality="disputed"), *data[3:], data[0],
            replace(data[0], open_ms=16 * BAR_MS),
        ], service.clock())
        await service.refresh("BTC")
        response = await self.client.get(path)
        self.assertEqual(response.status_code, 200)
        items = {item["interval"]: item for item in response.json()["items"]}
        for interval, target, end, counts in (("15m", 35, 17, [9, 7, 7]), ("1h", 140, 16, [8, 7, 7]),
                                               ("4h", 560, 16, [8, 7, 7])):
            with self.subTest(interval=interval):
                for source, verified in zip(items[interval]["sources"], counts):
                    self.assertEqual(source["backfill"], {
                        "window_start_at": timestamp((end - target) * BAR_MS),
                        "window_end_at": timestamp(end * BAR_MS),
                        "verified_15m_bars": verified,
                        "expected_15m_bars": target,
                        "percent": round(verified * 100 / target, 1),
                    })

        await service.store.save_bars([data[2]], service.clock())
        await service.refresh("BTC")
        item = (await self.client.get(path + "&interval=15m")).json()["items"][0]
        self.assertEqual(item["sources"][2]["backfill"]["verified_15m_bars"], 8)

    async def test_event_snapshot_and_filters_end_to_end(self):
        from backend.cvd.contracts import BAR_MS
        from test_cvd_bars import fixture

        now = 0
        self.runtime.cvd.clock = lambda: now
        self.runtime.cvd.live_after = 0
        self.runtime.cvd.catalog["BTC"] = {"binance": None, "okx": None, "bybit": None}
        created = await self.client.post("/v1/rules", json=self.payload, headers=self.headers)
        rule = created.json()
        self.runtime.cvd.settings = self.runtime.settings.model_copy(update={"cvd_mode": "live"})
        now = 8 * BAR_MS + 10_000
        await self.runtime.cvd.store.save_bars(fixture(), now)
        # Backdate the fixture's rule state to before the synthetic market sequence.
        async with self.runtime.db.connection() as db:
            await db.execute("UPDATE cvd_rule_state SET effective_after=0 WHERE rule_id=?", (rule["id"],))
            await db.commit()
        await self.runtime.cvd.evaluate("BTC", 8 * BAR_MS)
        result = await self.client.get("/v1/events", params={
            "kind": "market_trigger", "market_id": self.market, "rule_id": rule["id"],
            "delivery_status": "pending", "from": "1970-01-01T02:00:00.000Z", "limit": 1,
        })
        self.assertEqual(result.status_code, 200, result.text)
        page = result.json()
        self.assertEqual((page["page"], page["limit"], page["total"]), (1, 1, 1))
        self.assertNotIn("evidence", page["items"][0])
        detail = await self.client.get("/v1/events/" + page["items"][0]["id"])
        self.assertEqual(detail.status_code, 200, detail.text)
        event = detail.json()
        evidence = event["evidence"]
        self.assertEqual(event["rule_snapshot"]["type"], "cvd_divergence")
        self.assertEqual(evidence["confirmed_at"], event["occurred_at"])
        self.assertEqual(evidence["delta_qty"], "12")
        self.assertFalse(event["data_revised"])
        after = await self.client.get("/v1/events", params={"to": event["occurred_at"]})
        self.assertEqual(after.json()["total"], 0)
