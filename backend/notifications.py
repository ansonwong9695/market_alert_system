"""Asynchronous Bark delivery with email fallback and job recovery."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Dict, Optional

import aiosmtplib
import httpx

from backend.settings import Settings
from backend.storage import Database, utc_now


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
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings
        self.wake = asyncio.Event()
        self.client = settings.http_client(settings.bark_server_url, timeout=4)

    async def run(self) -> None:
        while True:
            self.wake.clear()
            jobs = await self.database.pending_jobs()
            if not jobs:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=5)
                except asyncio.TimeoutError:
                    pass
                continue
            for job in jobs:
                await self.deliver(dict(job))

    async def deliver(self, job: Dict[str, Any]) -> None:
        event_id = job["id"]
        if datetime.now(timezone.utc) - _parse_time(job["occurred_at"]) > timedelta(minutes=15):
            await self.database.update_job(event_id, status="expired", error_code="expired")
            return
        link = f"{self.settings.public_base_url.rstrip('/')}/events/{event_id}"
        body = f"{job['title']}\n触发时间：{job['occurred_at']}\n{link}"
        if job["mode"] == "email":
            accepted = await self._send_email(job["title"], body)
            await self.database.update_job(
                event_id, status="channel_accepted" if accepted else "failed",
                final_channel="email" if accepted else None, accepted_at=utc_now() if accepted else None,
                error_code=None if accepted else "email_delivery_failed",
            )
            return

        await self.database.update_job(event_id, status="sending")
        for attempt in range(4):
            await self.database.update_job(event_id, attempt_count=attempt + 1, last_attempt_at=utc_now())
            accepted = await self._send_bark(job["title"], body, link, job["mode"])
            if accepted:
                await self.database.update_job(
                    event_id, status="channel_accepted", final_channel="bark", accepted_at=utc_now(), error_code=None
                )
                return
            if attempt < 3:
                await asyncio.sleep(attempt + 1)

        accepted = await self._send_email(job["title"], body)
        await self.database.update_job(
            event_id, status="channel_accepted" if accepted else "failed", final_channel="email" if accepted else None,
            fallback_triggered=True, accepted_at=utc_now() if accepted else None,
            error_code=None if accepted else "delivery_failed",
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
            return data.get("code") == 200 and data.get("message") == "success"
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
