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
from .schedule_formatter import (
    format_schedule,
    format_teacher_schedule,
    format_teacher_weekday_schedule,
    format_weekday_schedule,
)
from .schedule_service import ScheduleRepository, ScheduleSnapshot, parse_flexible_date
from .storage import Storage
from .teacher_schedule import available_teachers, teacher_key, teacher_names

logger = logging.getLogger(__name__)

MENU = [
    ["Сегодня", "Завтра"],
    ["На дату", "Неделя"],
    ["Другое расписание"],
    ["Выбрать группу"],
    ["Выбрать преподавателя"],
]
ALIASES = {
    "сегодня": "/today",
    "завтра": "/tomorrow",
    "на дату": "/date",
    "неделя": "/week",
    "другое расписание": "/preview",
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
        if command in {"/start", "/menu", "/help", "/setup"}:
            self._menu(user_id)
        elif command in {"/group", "/teacher"}:
            self._select(user_id, command, argument)
        elif command in {"/today", "/tomorrow"}:
            self._day(user_id, today + dt.timedelta(days=int(command == "/tomorrow")))
        elif command in {"/date", "/preview"}:
            self._show_date(user_id, command, argument)
        elif command == "/week":
            self._week(user_id, today)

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
        if target := self._target(
            user_id, command.removeprefix("/"), argument, snapshot, command
        ):
            target_type, target_name = target
            self.storage.set_binding(user_id, None, target_name, target_type)
            self._menu(user_id)

    def _target(
        self,
        user_id: int,
        kind: str,
        argument: str,
        snapshot: ScheduleSnapshot,
        command: str,
    ) -> tuple[str, str] | None:
        if kind == "group":
            groups = snapshot.groups()
            group = normalize_group(argument)
            if group in groups:
                return kind, group
            intro = "Группа не найдена.\n" if argument else ""
            example = groups[0].upper() if groups else "11 АРХ"
            self.api.send(
                user_id,
                f"{intro}Отправьте команду с названием группы, например {command} {example}.\n\n"
                + ", ".join(group.upper() for group in groups),
            )
            return None

        key = teacher_key(argument)
        if not key:
            self.api.send(user_id, f"Отправьте {command} и фамилию преподавателя.")
            return None
        names = {teacher_key(name): name for name in available_teachers(snapshot)}
        if key in names:
            return kind, names[key]
        try:
            for value in self.replacements.recent_teachers():
                for name in teacher_names(value):
                    names.setdefault(teacher_key(name), name)
        except (OSError, http.client.HTTPException, ValueError, RuntimeError):
            logger.exception("Could not list teachers from replacements")
        if key in names:
            return kind, names[key]
        matches = sorted(
            name for candidate, name in names.items() if candidate.startswith(key)
        )
        if len(matches) == 1:
            return kind, matches[0]
        text = "Преподаватель не найден."
        if matches:
            text = "Уточните фамилию и инициалы:\n" + "\n".join(
                f"{command} {name}" for name in matches[:10]
            )
        self.api.send(user_id, text)
        return None

    def _show_date(self, user_id: int, command: str, argument: str) -> None:
        if command == "/preview":
            parts = argument.split(maxsplit=2)
            if len(parts) != 3 or parts[1].casefold() not in {"group", "teacher"}:
                self.api.send(
                    user_id,
                    "Введите /preview ДД.ММ.ГГГГ group НАЗВАНИЕ или "
                    "/preview ДД.ММ.ГГГГ teacher ФАМИЛИЯ.",
                )
                return
            raw_date, kind, name = parts
        else:
            raw_date = argument

        try:
            date = parse_flexible_date(raw_date)
        except ValueError:
            self.api.send(
                user_id, f"Укажите дату в формате ДД.ММ.ГГГГ после {command}."
            )
            return
        if command == "/date":
            self._day(user_id, date)
            return
        snapshot = self.schedules.snapshot()
        kind = kind.casefold()
        prefix = f"/preview {raw_date} {kind}"
        if target := self._target(user_id, kind, name, snapshot, prefix):
            self._send_day(user_id, date, *target, snapshot)

    def _day(self, user_id: int, date: dt.date) -> None:
        binding = self.storage.get_binding(user_id, None)
        if not binding:
            self._menu(user_id)
            return
        self._send_day(
            user_id,
            date,
            binding["target_type"],
            binding["target_name"],
            self.schedules.snapshot(),
        )

    def _missing_target(self, user_id: int) -> None:
        self.api.send(
            user_id,
            "Расписание изменилось. Выберите группу или преподавателя снова.",
            buttons=MENU,
        )

    def _send_day(
        self,
        user_id: int,
        date: dt.date,
        target_type: str,
        target_name: str,
        snapshot: ScheduleSnapshot,
    ) -> None:
        try:
            item = self.replacements.find_for_date(date)
            replacements = (
                self.replacements.replacements_for_item(item) if item else None
            )
            schedule = schedule_for_target(
                snapshot,
                target_type,
                target_name,
                date,
                self.numerator_week_start,
                replacements,
            )
        except KeyError:
            self._missing_target(user_id)
            return
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            RuntimeError,
            OverflowError,
        ):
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

    def _week(self, user_id: int, today: dt.date) -> None:
        binding = self.storage.get_binding(user_id, None)
        if not binding:
            self._menu(user_id)
            return
        snapshot = self.schedules.snapshot()
        kind, name = binding["target_type"], binding["target_name"]
        formatter = (
            format_teacher_weekday_schedule
            if kind == "teacher"
            else format_weekday_schedule
        )
        monday = today - dt.timedelta(days=today.weekday())
        days = []
        try:
            for offset in range(6):
                date = monday + dt.timedelta(days=offset)
                variants = [
                    schedule_for_target(
                        snapshot, kind, name, target_date, self.numerator_week_start
                    )
                    for target_date in (date, date + dt.timedelta(days=7))
                ]
                pairs = {day["week_type"]: day["pairs"] for day in variants}
                if offset < 5 or any(pairs.values()):
                    days.append(
                        formatter(
                            name,
                            variants[0]["weekday"],
                            pairs["числитель"],
                            pairs["знаменатель"],
                        )
                    )
        except KeyError:
            self._missing_target(user_id)
            return
        self.api.send(user_id, "\n\n".join(days), formatted=True)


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
