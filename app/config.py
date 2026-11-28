from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field
from pathlib import Path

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
        )
