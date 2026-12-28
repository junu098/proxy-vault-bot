import logging
import re
from collections import deque
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DATA_DIR = Path("data")
BASE_LOG_DIR = Path("logs")
DB_FILE = DATA_DIR / "proxy_vault.db"

_SECRET_PATTERNS = (
    (re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"), "bot<REDACTED>"),
    (re.compile(r"(https?|socks[45])://[^:@\s/]+:[^@\s/]+@", re.I), r"\1://<REDACTED>@"),
)


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    out = text
    for rx, repl in _SECRET_PATTERNS:
        out = rx.sub(repl, out)
    return out


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_today_str() -> str:
    return utc_now().date().isoformat()


def utc_hour_key() -> str:
    return utc_now().strftime("%Y-%m-%d %H")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    owner_id: int = Field(default=0, alias="OWNER_ID")
    log_group_id: str = Field(default="", alias="LOG_GROUP_ID")
    file_channel_id: str = Field(default="", alias="FILE_CHANNEL_ID")
    logs_secret: str = Field(default="", alias="LOGS_SECRET")
    allow_public_logs: bool = Field(default=False, alias="ALLOW_PUBLIC_LOGS")
    port: int = Field(default=8000, alias="PORT")

    # Checker tuning (conservative defaults so Telegram polling stays responsive on small instances)
    check_concurrency: int = Field(default=40, ge=10, le=500, alias="CHECK_CONCURRENCY")
    user_check_concurrency: int = Field(default=25, ge=5, le=100, alias="USER_CHECK_CONCURRENCY")
    dnsbl_concurrency: int = Field(default=12, ge=5, le=150, alias="DNSBL_CONCURRENCY")
    ptr_concurrency: int = Field(default=12, ge=5, le=150, alias="PTR_CONCURRENCY")
    check_connect_timeout: float = Field(default=2.0, gt=0.2, le=15.0, alias="CHECK_CONNECT_TIMEOUT")
    check_total_timeout: float = Field(default=3.5, gt=0.5, le=30.0, alias="CHECK_TOTAL_TIMEOUT")
    socks_connect_timeout: float = Field(default=3.0, gt=0.2, le=20.0, alias="SOCKS_CONNECT_TIMEOUT")
    socks_total_timeout: float = Field(default=4.8, gt=0.5, le=30.0, alias="SOCKS_TOTAL_TIMEOUT")

    # Optional self-hosted echo endpoint (e.g. Cloudflare Worker) returning {"ip": "...", "headers": {...}}
    echo_url: Optional[str] = Field(default=None, alias="ECHO_URL")

    # Periodic re-checker (keeps verified pool fresh by pruning dead proxies)
    recheck_interval_seconds: int = Field(default=1800, ge=60, le=86400, alias="RECHECK_INTERVAL_SECONDS")
    recheck_batch_size: int = Field(default=150, ge=10, le=1000, alias="RECHECK_BATCH_SIZE")
    recheck_min_age_seconds: int = Field(default=1200, ge=60, le=86400, alias="RECHECK_MIN_AGE_SECONDS")


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Redacts message, args, AND formatted exception tracebacks on stdout and LOG_RING
        return redact_secrets(super().format(record))


class RingBufferLogHandler(logging.Handler):
    def __init__(self, maxlen: int = 600):
        super().__init__()
        self.buffer: deque[str] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord):
        try:
            ts = utc_now().strftime("%Y-%m-%d %H:%M:%S")
            self.buffer.append(f"[{ts}] {self.format(record)}")
        except Exception:
            pass

    def get_lines(self) -> list[str]:
        return list(self.buffer)


LOG_RING = RingBufferLogHandler(maxlen=600)
_logging_configured = False


def setup_logging() -> logging.Logger:
    global _logging_configured
    root = logging.getLogger("proxy_vault")
    if not _logging_configured:
        root.setLevel(logging.INFO)
        fmt = _RedactingFormatter("%(message)s")

        sh = logging.StreamHandler()
        sh.setFormatter(fmt)

        LOG_RING.setFormatter(fmt)

        root.handlers.clear()
        root.addHandler(sh)
        root.addHandler(LOG_RING)
        root.propagate = False
        _logging_configured = True
    return root


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache():
    get_settings.cache_clear()
