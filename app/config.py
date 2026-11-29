from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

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
            calendar_public_url=parse_calendar_public_url(
                os.getenv("CALENDAR_PUBLIC_URL", "")
            ),
            calendar_port=calendar_port,
            replacement_check_minutes=max(
                1, int(os.getenv("REPLACEMENT_CHECK_MINUTES", "10"))
            ),
            autopost_enabled=os.getenv("AUTOPOST_ENABLED", "true").strip().casefold()
            in {"1", "true", "on", "yes", "да"},
        )
