import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import aiosmtplib

from backend.notifications import NotificationWorker
from backend.settings import Settings
from backend.storage import Database


SMTP_ENV = {
    "SMTP_HOST": "smtp.example.com",
    "SMTP_PORT": "587",
    "SMTP_SECURE": "false",
    "SMTP_USER": "sender@example.com",
    "SMTP_PASS": "test-authorization-code",
    "MAIL_FROM": "sender@example.com",
    "MAIL_TO": "recipient@example.com",
}


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.database = Database(self.path)
        await self.database.initialize()
        self.worker = NotificationWorker(self.database, self.smtp_settings())

    async def asyncTearDown(self):
        await self.worker.close()
        for suffix in ("", "-shm", "-wal"):
            try:
                os.remove(self.path + suffix)
            except FileNotFoundError:
                pass

    def smtp_settings(self, **overrides):
        with patch.dict(os.environ, SMTP_ENV | overrides, clear=True):
            return Settings(_env_file=None)

    async def make_job(self, mode="email"):
        await self.database.save_test_event("smtp-test", mode, "行情提醒测试")
        return dict((await self.database.pending_jobs())[0])

    async def test_smtp_587_requires_starttls_and_preserves_unicode(self):
        with patch("aiosmtplib.send", new_callable=AsyncMock, return_value=({}, "queued")) as send:
            accepted = await self.worker._send_email("行情预警", "BTC 已到价\n查看触发详情")
        self.assertTrue(accepted)
        send.assert_awaited_once()
        message = send.call_args.args[0]
        self.assertEqual(message["Subject"], "行情预警")
        self.assertEqual(message["From"], SMTP_ENV["MAIL_FROM"])
        self.assertEqual(message["To"], SMTP_ENV["MAIL_TO"])
        self.assertIn("BTC 已到价", message.get_content())
        arguments = send.call_args.kwargs
        self.assertEqual(arguments["hostname"], "smtp.example.com")
        self.assertEqual(arguments["port"], 587)
        self.assertEqual(arguments["username"], SMTP_ENV["SMTP_USER"])
        self.assertEqual(arguments["password"], SMTP_ENV["SMTP_PASS"])
        self.assertFalse(arguments["use_tls"])
        self.assertTrue(arguments["start_tls"])
        self.assertTrue(arguments["validate_certs"])
        self.assertLessEqual(arguments["timeout"], 5)

    async def test_smtp_465_uses_implicit_tls(self):
        settings = self.smtp_settings(SMTP_PORT="465", SMTP_SECURE="true")
        with patch.object(self.worker, "settings", settings):
            with patch("aiosmtplib.send", new_callable=AsyncMock, return_value=({}, "queued")) as send:
                self.assertTrue(await self.worker._send_email("test", "body"))
        self.assertTrue(send.call_args.kwargs["use_tls"])
        self.assertFalse(send.call_args.kwargs["start_tls"])

    async def test_missing_smtp_settings_skip_network(self):
        for variable in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "MAIL_FROM", "MAIL_TO"):
            settings = self.smtp_settings(**{variable: ""})
            with self.subTest(variable=variable), patch.object(self.worker, "settings", settings):
                with patch("aiosmtplib.send", new_callable=AsyncMock) as send:
                    self.assertFalse(self.worker.email_configured())
                    self.assertFalse(await self.worker._send_email("test", "body"))
                    send.assert_not_awaited()

    async def test_invalid_smtp_port_or_secure_flag_skip_network(self):
        for settings in (
            {"SMTP_PORT": "invalid"}, {"SMTP_PORT": "0"}, {"SMTP_PORT": "65536"},
            {"SMTP_SECURE": "invalid"},
        ):
            with self.subTest(settings=settings), patch.object(self.worker, "settings", self.smtp_settings(**settings)):
                with patch("aiosmtplib.send", new_callable=AsyncMock) as send:
                    self.assertFalse(self.worker.email_configured())
                    self.assertFalse(await self.worker._send_email("test", "body"))
                    send.assert_not_awaited()

    async def test_smtp_errors_return_failure_without_exposing_credentials(self):
        errors = (
            aiosmtplib.SMTPAuthenticationError(535, "authorization rejected"),
            aiosmtplib.SMTPNotSupported("STARTTLS unavailable"),
            OSError("connection failed"),
            asyncio.TimeoutError(),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                with patch("aiosmtplib.send", new_callable=AsyncMock, side_effect=error):
                    self.assertFalse(await self.worker._send_email("test", "body"))

    async def test_rejected_recipient_is_not_accepted(self):
        rejected = {"recipient@example.com": (550, "recipient rejected")}
        with patch("aiosmtplib.send", new_callable=AsyncMock, return_value=(rejected, "response")):
            self.assertFalse(await self.worker._send_email("test", "body"))

    async def test_header_injection_returns_failure_without_sending(self):
        with patch("aiosmtplib.send", new_callable=AsyncMock) as send:
            self.assertFalse(await self.worker._send_email("test\r\nBcc: other@example.com", "body"))
            send.assert_not_awaited()

    async def test_direct_email_saves_channel_acceptance(self):
        job = await self.make_job()
        with patch("aiosmtplib.send", new_callable=AsyncMock, return_value=({}, "queued")) as send:
            await self.worker.deliver(job)
        send.assert_awaited_once()
        stored = await self.database.get_event(job["id"])
        self.assertEqual(stored["status"], "channel_accepted")
        self.assertEqual(stored["final_channel"], "email")
        self.assertFalse(stored["fallback_triggered"])
        self.assertIsNotNone(stored["accepted_at"])
        self.assertIsNone(stored["error_code"])

    async def test_bark_exhaustion_falls_back_to_smtp(self):
        job = await self.make_job("normal")
        now = datetime.now(timezone.utc)
        self.worker.clock = lambda: now
        with patch.object(self.worker, "_send_bark", new_callable=AsyncMock, return_value=False) as bark:
            with patch("aiosmtplib.send", new_callable=AsyncMock, return_value=({}, "queued")) as send:
                for delay in (1, 2, 3):
                    await self.worker.deliver(job)
                    now += timedelta(seconds=delay)
                    job = dict((await self.database.pending_jobs())[0])
                    self.assertEqual(datetime.fromisoformat(job["next_attempt_at"].replace("Z", "+00:00")),
                                     now.replace(microsecond=(now.microsecond // 1000) * 1000))
                await self.worker.deliver(job)
                await self.worker.deliver(dict((await self.database.pending_jobs())[0]))
        self.assertEqual(bark.await_count, 4)
        send.assert_awaited_once()
        stored = await self.database.get_event(job["id"])
        self.assertEqual(stored["status"], "channel_accepted")
        self.assertEqual(stored["final_channel"], "email")
        self.assertTrue(stored["fallback_triggered"])

    async def test_retry_survives_restart_and_does_not_block_a_due_job(self):
        job = await self.make_job("normal")
        now = datetime.fromisoformat(job["occurred_at"].replace("Z", "+00:00"))
        self.worker.clock = lambda: now
        with patch.object(self.worker, "_send_bark", new_callable=AsyncMock, return_value=False) as bark:
            await self.worker.deliver(job)
        self.assertEqual(bark.await_count, 1)
        await self.database.save_test_event("second", "email", "仍可立即执行")
        due = await self.database.pending_jobs(self.worker.clock_text())
        self.assertEqual([row["id"] for row in due], ["second"])
        other = NotificationWorker(Database(self.path), self.smtp_settings(), clock=lambda: now + timedelta(seconds=1))
        self.addAsyncCleanup(other.close)
        first = (await other.database.pending_jobs(other.clock_text()))[0]
        self.assertEqual(first["attempt_count"], 1)
        with patch.object(other, "_send_bark", new_callable=AsyncMock, return_value=True) as delivered:
            await other.deliver(dict(first))
        delivered.assert_awaited_once()
        self.assertEqual((await other.database.get_event(job["id"]))["attempt_count"], 2)

    async def test_fallback_expiration_and_event_anchor(self):
        job = await self.make_job("normal")
        now = datetime.fromisoformat(job["occurred_at"].replace("Z", "+00:00")) + timedelta(minutes=14)
        self.worker.clock = lambda: now
        await self.database.update_job(job["id"], attempt_count=3)
        job = dict((await self.database.pending_jobs())[0])
        self.worker.settings = self.smtp_settings(PUBLIC_BASE_URL="http://example.test")
        with patch.object(self.worker, "_send_bark", new_callable=AsyncMock, return_value=False) as bark:
            await self.worker.deliver(job)
        self.assertEqual(bark.await_args.args[2], "http://example.test/#event=smtp-test")
        now += timedelta(minutes=2)
        with patch.object(self.worker, "_send_email", new_callable=AsyncMock) as email:
            await self.worker.deliver(dict((await self.database.pending_jobs())[0]))
        email.assert_not_awaited()
        self.assertEqual((await self.database.get_event(job["id"]))["status"], "expired")

    async def test_failed_smtp_marks_email_task_failed(self):
        job = await self.make_job()
        with patch("aiosmtplib.send", new_callable=AsyncMock, side_effect=OSError("unreachable")):
            await self.worker.deliver(job)
        stored = await self.database.get_event(job["id"])
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(stored["error_code"], "email_delivery_failed")
        self.assertIsNone(stored["accepted_at"])

    async def test_expired_email_does_not_send(self):
        job = await self.make_job()
        job["occurred_at"] = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
        with patch("aiosmtplib.send", new_callable=AsyncMock) as send:
            await self.worker.deliver(job)
        send.assert_not_awaited()
        self.assertEqual((await self.database.get_event(job["id"]))["status"], "expired")


if __name__ == "__main__":
    unittest.main()
