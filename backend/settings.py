"""Process configuration loaded from the project .env and environment."""

from pathlib import Path
from typing import Literal
from urllib.request import getproxies, proxy_bypass, proxy_bypass_environment

import httpx

from backend.cvd.contracts import ASSETS, INTERVALS, Mode
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    app_env: str = "production"
    app_username: str = "admin"
    app_password: SecretStr = SecretStr("")
    public_base_url: str = ""
    database_path: str = "./data/alerts.db"

    cvd_mode: Mode = "off"
    cvd_symbols: str = "BTC"
    cvd_intervals: str = "15m"
    cvd_directions: str = "bottom"
    cvd_retention_days: int = Field(default=90, ge=7)

    @field_validator("cvd_symbols", "cvd_intervals", "cvd_directions")
    @classmethod
    def validate_cvd_scope(cls, value: str, info):
        allowed = {"cvd_symbols": ASSETS, "cvd_intervals": INTERVALS,
                   "cvd_directions": ("bottom", "top", "both")}[info.field_name]
        items = tuple(dict.fromkeys(item.strip() for item in value.split(",")))
        if not all(item in allowed for item in items):
            raise ValueError("unsupported CVD scope")
        return ",".join(items)

    bark_server_url: str = "https://api.day.app"
    bark_device_key: SecretStr = SecretStr("")
    bark_ring_enabled: bool = False

    smtp_host: str = ""
    # SMTP is optional. Its delivery config validates these without blocking startup.
    smtp_port: str | None = None
    smtp_secure: str = "false"
    smtp_user: str = ""
    smtp_pass: SecretStr = SecretStr("")
    mail_from: str = ""
    mail_to: str = ""

    https_proxy: str = Field(default="", repr=False)
    wss_proxy: str = Field(default="", repr=False)
    no_proxy: str | None = None

    @field_validator("bark_ring_enabled", mode="before")
    @classmethod
    def parse_ring_flag(cls, value: str | bool) -> bool:
        return value.lower() == "true" if isinstance(value, str) else value

    def _bypasses_proxy(self, url: httpx.URL) -> bool:
        port = url.port or (443 if url.scheme in ("https", "wss") else 80)
        host = f"{url.host}:{port}"
        if self.no_proxy is not None:
            return proxy_bypass_environment(host, {"no": self.no_proxy})
        return proxy_bypass(host)

    def http_client(self, base_url: str, *, timeout: float) -> httpx.AsyncClient:
        url = httpx.URL(base_url)
        if url.host and self._bypasses_proxy(url):
            return httpx.AsyncClient(timeout=timeout, mounts={f"all://{url.netloc.decode()}": None})
        proxy = self.https_proxy if url.scheme == "https" else ""
        if proxy and "://" not in proxy:
            proxy = f"http://{proxy}"
        return httpx.AsyncClient(timeout=timeout, proxy=proxy or None)

    def websocket_proxy(self, url: str) -> str | Literal[True] | None:
        if self._bypasses_proxy(httpx.URL(url)):
            return None
        if self.wss_proxy:
            return self.wss_proxy
        if self.https_proxy:
            proxies = getproxies()
            if not (proxies.get("wss") or proxies.get("socks")):
                return self.https_proxy if "://" in self.https_proxy else f"http://{self.https_proxy}"
        return True  # websockets discovers environment and system proxies.
