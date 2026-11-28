from __future__ import annotations

import datetime as dt
import http.client
import logging
import time
from typing import Any
from zoneinfo import ZoneInfo

from .config import Config
from .max_api import MaxAPI, MaxAPIError
from .pdf_parser import normalize_group
from .replacement_service import ReplacementRepository
from .schedule_calculator import schedule_for_target
from .schedule_formatter import format_schedule, format_teacher_schedule
from .schedule_service import ScheduleRepository
from .storage import Storage
from .teacher_schedule import available_teachers, teacher_key

logger = logging.getLogger(__name__)

MENU = [["Сегодня", "Завтра"], ["Выбрать группу"], ["Выбрать преподавателя"]]
ALIASES = {
    "сегодня": "/today",
    "завтра": "/tomorrow",
    "выбрать группу": "/group",
    "выбрать преподавателя": "/teacher",
}


class MaxBot:
    def __init__(
        self,
        api: MaxAPI,
        storage: Storage,
        schedules: ScheduleRepository,
        replacements: ReplacementRepository,
        numerator_week_start: dt.date,
    ):
        self.api = api
        self.storage = storage
        self.schedules = schedules
        self.replacements = replacements
        self.numerator_week_start = numerator_week_start

    def handle(self, update: dict[str, Any], today: dt.date) -> None:
        update_type = update.get("update_type")
        if update_type == "bot_started":
            user = update.get("user") or {}
            if type(user.get("user_id")) is int and not user.get("is_bot"):
                self._menu(user["user_id"])
            return
        if update_type != "message_created":
            return
        message = update.get("message") or {}
        if (message.get("recipient") or {}).get("chat_type") != "dialog":
            return
        sender = message.get("sender") or {}
        user_id = sender.get("user_id")
        text = (message.get("body") or {}).get("text")
        if (
            type(user_id) is not int
            or sender.get("is_bot")
            or not isinstance(text, str)
        ):
            return
        text = text.strip()
        parts = ALIASES.get(text.casefold(), text).split(maxsplit=1)
        if not parts:
            return
        command = parts[0].casefold()
        argument = parts[1] if len(parts) == 2 else ""
        if command in {"/start", "/menu", "/help"}:
            self._menu(user_id)
        elif command in {"/group", "/teacher"}:
            self._select(user_id, command, argument)
        elif command in {"/today", "/tomorrow"}:
            self._day(user_id, today + dt.timedelta(days=int(command == "/tomorrow")))

    def _menu(self, user_id: int) -> None:
        binding = self.storage.get_binding(user_id, None)
        text = (
            f"Выбрано расписание: {binding['target_name']}."
            if binding
            else "Выберите группу или преподавателя."
        )
        self.api.send(user_id, text, buttons=MENU)

    def _select(self, user_id: int, command: str, argument: str) -> None:
        snapshot = self.schedules.snapshot()
        if command == "/group":
            groups = snapshot.groups()
            group = normalize_group(argument)
            if group not in groups:
                intro = "Группа не найдена.\n" if argument else ""
                example = f"/group {groups[0].upper()}" if groups else "/group 11 АРХ"
                self.api.send(
                    user_id,
                    f"{intro}Отправьте команду с названием группы, например {example}.\n\n"
                    + ", ".join(group.upper() for group in groups),
                )
                return
            target_type, target_name = "group", group
        else:
            key = teacher_key(argument)
            if not key:
                self.api.send(user_id, "Отправьте /teacher и фамилию преподавателя.")
                return
            teachers = available_teachers(snapshot)
            exact = [name for name in teachers if teacher_key(name) == key]
            matches = exact or [
                name for name in teachers if teacher_key(name).startswith(key)
            ]
            if len(matches) != 1:
                text = "Преподаватель не найден."
                if matches:
                    text = "Уточните фамилию и инициалы:\n" + "\n".join(
                        f"/teacher {name}" for name in matches[:10]
                    )
                self.api.send(user_id, text)
                return
            target_type, target_name = "teacher", matches[0]
        self.storage.set_binding(user_id, None, target_name, target_type)
        self._menu(user_id)

    def _day(self, user_id: int, date: dt.date) -> None:
        binding = self.storage.get_binding(user_id, None)
        if not binding:
            self._menu(user_id)
            return
        target_type = binding["target_type"]
        try:
            item = self.replacements.find_for_date(date)
            replacements = (
                self.replacements.replacements_for_item(item) if item else None
            )
            schedule = schedule_for_target(
                self.schedules.snapshot(),
                target_type,
                binding["target_name"],
                date,
                self.numerator_week_start,
                replacements,
            )
        except KeyError:
            self.api.send(
                user_id,
                "Расписание изменилось. Выберите группу или преподавателя снова.",
                buttons=MENU,
            )
            return
        except (OSError, http.client.HTTPException, ValueError, RuntimeError):
            logger.exception("Could not calculate schedule")
            self.api.send(user_id, "Не удалось получить расписание. Попробуйте позже.")
            return
        note = (
            None
            if item
            else "Файл замен на эту дату не найден — показано базовое расписание."
        )
        formatter = (
            format_teacher_schedule if target_type == "teacher" else format_schedule
        )
        self.api.send(user_id, formatter(schedule, note), formatted=True)


def run(config: Config) -> None:
    timezone = ZoneInfo(config.timezone)
    storage = Storage(config.data_dir)
    schedules = ScheduleRepository(storage, config.schedule_url)
    api = MaxAPI(config.token)
    bot = MaxBot(
        api,
        storage,
        schedules,
        ReplacementRepository(config.replacements_url),
        config.numerator_week_start,
    )
    marker = None
    next_refresh = 0.0
    retry_delay = 1
    while True:
        if time.monotonic() >= next_refresh:
            try:
                _, status = schedules.refresh(
                    force=not schedules.has_cache,
                    expected_semester=config.expected_semester,
                )
                logger.info("%s", status)
            except (OSError, http.client.HTTPException, ValueError, RuntimeError):
                if (
                    not schedules.has_cache
                    or schedules.cache.get("semester_key") != config.expected_semester
                ):
                    raise
                logger.exception("Schedule refresh failed; using the existing cache")
            next_refresh = time.monotonic() + config.refresh_interval_minutes * 60

        try:
            next_marker, updates = api.updates(marker)
        except (
            MaxAPIError,
            OSError,
            http.client.HTTPException,
            ValueError,
            TypeError,
        ) as error:
            if isinstance(error, MaxAPIError) and error.status in {401, 403, 405}:
                raise
            logger.warning("MAX long polling failed: %s", type(error).__name__)
            time.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 60)
            continue
        retry_delay = 1
        for update in updates:
            try:
                bot.handle(update, dt.datetime.now(timezone).date())
            except MaxAPIError as error:
                if error.status in {401, 405}:
                    raise
                logger.warning("MAX rejected a reply: HTTP %s", error.status)
                if error.status == 429:
                    time.sleep(1)
            except (OSError, http.client.HTTPException, TypeError, ValueError):
                logger.exception("Could not handle MAX update")
        marker = next_marker
