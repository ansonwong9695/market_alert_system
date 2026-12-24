import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, call, patch

import httpx

from backend.main import Runtime
from backend.settings import Settings


class SettingsTests(unittest.TestCase):
    def test_dotenv_loads_settings_without_export_and_environment_takes_priority(self):
        with TemporaryDirectory() as directory:
            dotenv = Path(directory) / ".env"
            dotenv.write_text(
                "APP_ENV=development\nAPP_USERNAME=file-user\nAPP_PASSWORD=file-password\n"
                "PUBLIC_BASE_URL=http://192.0.2.1:8080\nBARK_DEVICE_KEY=fake-bark-key\n"
                "BARK_RING_ENABLED=true\nSMTP_PASS=fake-auth-code\n"
                "UNRELATED_SETTING=ignored\n",
                encoding="utf-8",
            )
            with patch.dict(Settings.model_config, env_file=dotenv):
                with patch.dict(os.environ, {"APP_USERNAME": "exported-user"}, clear=True):
                    settings = Settings()
                    self.assertNotIn("APP_PASSWORD", os.environ)

        self.assertEqual(settings.app_username, "exported-user")
        self.assertEqual(settings.app_env, "development")
        self.assertEqual(settings.public_base_url, "http://192.0.2.1:8080")
        self.assertTrue(settings.bark_ring_enabled)
        self.assertEqual(settings.app_password.get_secret_value(), "file-password")
        self.assertEqual(settings.bark_device_key.get_secret_value(), "fake-bark-key")
        self.assertEqual(settings.smtp_pass.get_secret_value(), "fake-auth-code")
        for secret in ("file-password", "fake-bark-key", "fake-auth-code"):
            self.assertNotIn(secret, repr(settings))


class SettingsIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_uses_dotenv_for_bark_binance_and_database(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            dotenv = root / ".env"
            database_path = str(root / "settings.db")
            dotenv.write_text(
                f"DATABASE_PATH={database_path}\n"
                "HTTPS_PROXY=http://127.0.0.1:7892\nwss_proxy=http://127.0.0.1:7890\n"
                "BARK_SERVER_URL=https://bark.example.com\nBARK_DEVICE_KEY=fake-bark-key\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True), patch("backend.settings.proxy_bypass", return_value=False):
                with patch("backend.settings.httpx.AsyncClient") as client:
                    bark = client.return_value
                    bark.post = AsyncMock(return_value=httpx.Response(200, json={"code": 200, "message": "success"}))
                    catalog = client.return_value.__aenter__.return_value
                    catalog.get = AsyncMock(return_value=httpx.Response(
                        200,
                        request=httpx.Request("GET", "https://fapi.binance.com/fapi/v1/exchangeInfo"),
                        json={"symbols": [{
                            "symbol": "BTCUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
                            "status": "TRADING", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.1"}],
                        }]},
                    ))
                    runtime = Runtime(Settings(_env_file=dotenv))
                    self.assertEqual(runtime.db.path, database_path)
                    self.assertTrue(runtime.notifications.bark_configured())
                    self.assertTrue(await runtime.notifications._send_bark("title", "body", "link", "normal"))
                    self.assertEqual(bark.post.call_args.args, ("https://bark.example.com/push",))
                    self.assertEqual(bark.post.call_args.kwargs["json"]["device_key"], "fake-bark-key")
                    with patch("backend.market_data.connect", side_effect=asyncio.CancelledError) as connect:
                        with self.assertRaises(asyncio.CancelledError):
                            await runtime.market_data.run()
                    self.assertEqual(connect.call_args.kwargs["proxy"], "http://127.0.0.1:7890")
                    self.assertEqual(client.call_args_list, [
                        call(timeout=4, proxy="http://127.0.0.1:7892"),
                        call(timeout=8, proxy="http://127.0.0.1:7892"),
                    ])

    async def test_no_proxy_bypasses_configured_proxies_for_matching_hosts(self):
        with patch.dict(os.environ, {}, clear=True), patch("backend.settings.httpx.AsyncClient") as client:
            settings = Settings(
                _env_file=None,
                https_proxy="http://127.0.0.1:7892",
                wss_proxy="http://127.0.0.1:7890",
                no_proxy=".example.com",
            )
            settings.http_client("https://bark.example.com", timeout=4)
            client.assert_called_once_with(timeout=4, mounts={"all://bark.example.com": None})
            self.assertIsNone(settings.websocket_proxy("wss://stream.example.com"))
            self.assertEqual(settings.websocket_proxy("wss://fstream.binance.com"), "http://127.0.0.1:7890")
