from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .announcement_service import DEFAULT_ANNOUNCEMENT_URL, DEFAULT_IGNORED_TITLES
from .webhook import WEBHOOK_PATH

DEFAULT_SCHEDULE_URL = "https://disk.yandex.ru/d/tF4sAFicQhzBdA"
DEFAULT_REPLACEMENTS_URL = "https://disk.yandex.ru/d/F_GFm6_Qi9GYAQ"


def _load_env_file(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def parse_calendar_public_url(value: str) -> str:
    url = value.strip()
    if not url:
        return ""
    url = url.rstrip("/")
    error = "CALENDAR_PUBLIC_URL must be an HTTPS origin"
    if any(char.isspace() or char in "\\\"'=?#" for char in url):
        raise ValueError(error)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path
        or port == 0
        or parsed.netloc.endswith(":")
    ):
        raise ValueError(error)
    return url


def _validate_webhook_url(url: str) -> None:
    error = f"MAX_WEBHOOK_URL must be https://your-domain{WEBHOOK_PATH} without a port"
    if any(char.isspace() or char in "\\\"'?#" for char in url):
        raise ValueError(error)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or port is not None
        or parsed.netloc.endswith(":")
        or parsed.path != WEBHOOK_PATH
    ):
        raise ValueError(error)


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    schedule_url: str
    replacements_url: str
    data_dir: Path
    timezone: str
    numerator_week_start: dt.date
    refresh_interval_minutes: int
    log_level: str
    calendar_public_url: str = ""
    calendar_port: int = 8765
    replacement_check_minutes: int = 10
    autopost_enabled: bool = True
    webhook_url: str = ""
    webhook_port: int = 8766
    webhook_secret: str = field(default="", repr=False)
    announcement_url: str = DEFAULT_ANNOUNCEMENT_URL
    announcement_ignored_titles: tuple[str, ...] = DEFAULT_IGNORED_TITLES

    @property
    def expected_semester(self) -> str:
        week_start = self.numerator_week_start
        if week_start.month >= 8:
            return f"{week_start.year}-{week_start.year + 1}:semester-1"
        return f"{week_start.year - 1}-{week_start.year}:semester-2"

    @classmethod
    def from_env(cls) -> Config:
        _load_env_file()
        token = os.getenv("MAX_BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("Set MAX_BOT_TOKEN")

        raw_week_start = os.getenv("NUMERATOR_WEEK_START", "").strip()
        if not raw_week_start:
            raise ValueError(
                "Set NUMERATOR_WEEK_START to a Monday of a numerator week (YYYY-MM-DD)"
            )
        week_start = dt.date.fromisoformat(raw_week_start)
        if week_start.weekday() != 0:
            raise ValueError("NUMERATOR_WEEK_START must be a Monday")

        calendar_port = int(os.getenv("CALENDAR_PORT", "8765"))
        if not 1 <= calendar_port <= 65535:
            raise ValueError("CALENDAR_PORT must be between 1 and 65535")
        calendar_url = parse_calendar_public_url(os.getenv("CALENDAR_PUBLIC_URL", ""))
        webhook_url = os.getenv("MAX_WEBHOOK_URL", "").strip()
        webhook_secret = os.getenv("MAX_WEBHOOK_SECRET", "").strip()
        webhook_port = int(os.getenv("MAX_WEBHOOK_PORT", "8766"))
        if not 1 <= webhook_port <= 65535:
            raise ValueError("MAX_WEBHOOK_PORT must be between 1 and 65535")
        if webhook_url:
            _validate_webhook_url(webhook_url)
            if not re.fullmatch(r"[a-zA-Z0-9_-]{5,256}", webhook_secret):
                raise ValueError(
                    "Set MAX_WEBHOOK_SECRET to 5–256 letters, digits, hyphens or underscores"
                )
            if calendar_url and calendar_port == webhook_port:
                raise ValueError("MAX_WEBHOOK_PORT must differ from CALENDAR_PORT")
        elif webhook_secret:
            raise ValueError(
                "Set MAX_WEBHOOK_URL when MAX_WEBHOOK_SECRET is configured"
            )

        raw_ignored_titles = os.getenv("ANNOUNCEMENT_IGNORED_TITLES")
        announcement_ignored_titles = (
            DEFAULT_IGNORED_TITLES
            if raw_ignored_titles is None
            else tuple(
                item.strip() for item in raw_ignored_titles.split(",") if item.strip()
            )
        )

        return cls(
            token=token,
            schedule_url=os.getenv("SCHEDULE_YANDEX_URL", DEFAULT_SCHEDULE_URL).strip(),
            replacements_url=os.getenv(
                "REPLACEMENTS_YANDEX_URL", DEFAULT_REPLACEMENTS_URL
            ).strip(),
            data_dir=Path(os.getenv("DATA_DIR", "data")),
            timezone=os.getenv("BOT_TIMEZONE", "Europe/Saratov").strip(),
            numerator_week_start=week_start,
            refresh_interval_minutes=max(
                5, int(os.getenv("SCHEDULE_REFRESH_MINUTES", "60"))
            ),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
            calendar_public_url=calendar_url,
            webhook_url=webhook_url,
            webhook_port=webhook_port,
            webhook_secret=webhook_secret,
            calendar_port=calendar_port,
            replacement_check_minutes=max(
                1, int(os.getenv("REPLACEMENT_CHECK_MINUTES", "10"))
            ),
            autopost_enabled=os.getenv("AUTOPOST_ENABLED", "true").strip().casefold()
            in {"1", "true", "on", "yes", "да"},
            announcement_url=os.getenv(
                "ANNOUNCEMENT_URL", DEFAULT_ANNOUNCEMENT_URL
            ).strip(),
            announcement_ignored_titles=announcement_ignored_titles,
        )
