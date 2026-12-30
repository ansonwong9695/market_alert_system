"""Asynchronous Bark delivery with email fallback and job recovery."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Dict, Optional
from urllib.parse import quote

import aiosmtplib
import httpx

from backend.settings import Settings
from backend.storage import Database

LOGGER = logging.getLogger(__name__)


def _utc_clock() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass(frozen=True)
class SMTPConfig:
    hostname: str
    port: int
    use_tls: bool
    username: str
    password: str = field(repr=False)
    sender: str
    recipient: str

    @classmethod
    def from_settings(cls, settings: Settings) -> Optional[SMTPConfig]:
        hostname = settings.smtp_host.strip()
        username = settings.smtp_user.strip()
        password = settings.smtp_pass.get_secret_value()
        sender = settings.mail_from.strip()
        recipient = settings.mail_to.strip()
        secure = settings.smtp_secure.strip().lower()
        if not all((hostname, username, password, sender, recipient)) or secure not in ("true", "false"):
            return None
        try:
            port = int(settings.smtp_port) if settings.smtp_port is not None else (465 if secure == "true" else 587)
        except ValueError:
            return None
        if not 1 <= port <= 65535:
            return None
        return cls(hostname, port, secure == "true", username, password, sender, recipient)


class NotificationWorker:
    def __init__(self, database: Database, settings: Settings, clock=_utc_clock) -> None:
        self.database = database
        self.settings = settings
        self.clock = clock
        self.wake = asyncio.Event()
        self.client = settings.http_client(settings.bark_server_url, timeout=4)

    def clock_text(self) -> str:
        return _timestamp(self.clock())

    async def run(self) -> None:
        while True:
            self.wake.clear()
            jobs = await self.database.pending_jobs(self.clock_text(), limit=4)
            if jobs:
                outcomes = await asyncio.gather(*(self.deliver(dict(job)) for job in jobs), return_exceptions=True)
                errors = [type(result).__name__ for result in outcomes if isinstance(result, Exception)]
                if errors:
                    LOGGER.warning("Notification job processing failed: %s", ", ".join(errors))
                    await asyncio.sleep(1)
                continue
            due = await self.database.next_job_due()
            timeout = min(5, max(0.01, (_parse_time(due) - self.clock()).total_seconds())) if due else 5
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass

    async def _expire(self, job: Dict[str, Any]) -> bool:
        if self.clock() - _parse_time(job["occurred_at"]) <= timedelta(minutes=15):
            return False
        await self.database.update_job(job["id"], status="expired", error_code="expired", next_attempt_at=None)
        return True

    def _message(self, job: Dict[str, Any]) -> tuple[str, str]:
        link = f"{self.settings.public_base_url.rstrip('/')}/#event={quote(job['id'], safe='')}"
        evidence = json.loads(job["evidence"]) if job.get("evidence") else {}
        if evidence.get("kind") == "cvd_divergence":
            label = "低点" if evidence["direction"] == "bottom" else "高点"
            delta = evidence["delta_qty"]
            signed_delta = delta if delta.startswith("-") else f"+{delta}"
            body = (
                f"{label} {evidence['a']['price']} → {evidence['b']['price']} USDT，"
                f"聚合 CVD 变化 {signed_delta} {evidence['asset']}\n"
                f"Binance + OKX + Bybit · {evidence['confirmed_at']} 确认\n{link}"
            )
        else:
            body = f"{job['title']}\n触发时间：{job['occurred_at']}\n{link}"
        return link, body

    async def deliver(self, job: Dict[str, Any]) -> None:
        """Send one due attempt and persist the next attempt time."""
        if await self._expire(job):
            return
        event_id = job["id"]
        link, body = self._message(job)
        count = job.get("attempt_count", 0)
        if job["mode"] == "email" or count >= 4:
            fallback = job["mode"] != "email"
            await self.database.update_job(event_id, status="sending", fallback_triggered=fallback,
                                           last_attempt_at=self.clock_text(), next_attempt_at=None)
            if await self._expire(job):
                return
            accepted = await self._send_email(job["title"], body)
            await self.database.update_job(
                event_id, status="channel_accepted" if accepted else "failed",
                final_channel="email" if accepted else None, accepted_at=self.clock_text() if accepted else None,
                error_code=None if accepted else ("delivery_failed" if fallback else "email_delivery_failed"),
            )
            return

        attempt = count + 1
        await self.database.update_job(event_id, status="sending", attempt_count=attempt,
                                       last_attempt_at=self.clock_text(), next_attempt_at=None)
        if await self._expire(job):
            return
        accepted = await self._send_bark(job["title"], body, link, job["mode"])
        if accepted:
            await self.database.update_job(
                event_id, status="channel_accepted", final_channel="bark", accepted_at=self.clock_text(), error_code=None,
            )
        elif attempt < 4:
            await self.database.update_job(
                event_id, next_attempt_at=_timestamp(self.clock() + timedelta(seconds=attempt)),
            )

    async def _send_bark(self, title: str, body: str, url: str, mode: str) -> bool:
        base_url = self.settings.bark_server_url.rstrip("/")
        key = self.settings.bark_device_key.get_secret_value()
        if not key:
            return False
        payload: Dict[str, Any] = {"device_key": key, "title": title, "body": body, "url": url}
        if mode == "ring":
            payload.update({"call": "1", "level": "critical"})
        try:
            response = await self.client.post(f"{base_url}/push", json=payload, timeout=4)
            if not response.is_success:
                return False
            data = response.json()
            return isinstance(data, dict) and data.get("code") == 200 and data.get("message") == "success"
        except (httpx.HTTPError, ValueError):
            return False

    def bark_configured(self) -> bool:
        return bool(self.settings.bark_server_url.strip().rstrip("/")) and bool(
            self.settings.bark_device_key.get_secret_value().strip()
        )

    async def _send_email(self, subject: str, body: str) -> bool:
        config = SMTPConfig.from_settings(self.settings)
        if config is None:
            return False
        try:
            message = EmailMessage()
            message["From"] = config.sender
            message["To"] = config.recipient
            message["Subject"] = subject
            message.set_content(body)
            rejected, _ = await asyncio.wait_for(
                aiosmtplib.send(
                    message,
                    hostname=config.hostname,
                    port=config.port,
                    username=config.username,
                    password=config.password,
                    local_hostname="market-alert.local",
                    use_tls=config.use_tls,
                    start_tls=not config.use_tls,
                    validate_certs=True,
                    timeout=4,
                ),
                timeout=15,
            )
            return not rejected
        except (aiosmtplib.SMTPException, OSError, ValueError, asyncio.TimeoutError):
            return False

    def email_configured(self) -> bool:
        return SMTPConfig.from_settings(self.settings) is not None

    async def close(self) -> None:
        await self.client.aclose()
