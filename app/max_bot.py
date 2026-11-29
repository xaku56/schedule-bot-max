from __future__ import annotations

import datetime as dt
import http.client
import logging
import time
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from .autopost import AutopostService
from .calendar_service import CalendarService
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
from .webhook import Webhook

logger = logging.getLogger(__name__)

COMMANDS = {
    "start": "Главное меню",
    "group": "Список групп или выбор группы",
    "teacher": "Поиск и выбор преподавателя",
    "today": "Расписание на сегодня",
    "tomorrow": "Расписание на завтра",
    "date": "Расписание на указанную дату",
    "week": "Неделя: числитель и знаменатель",
    "preview": "Разово посмотреть другое расписание",
    "calendar": "Личная ссылка календаря",
    "autopost": "Управление автоотправкой",
}


MENU = [
    ["Сегодня", "Завтра"],
    ["На дату", "Неделя"],
    ["Другое расписание"],
    ["Выбрать группу"],
    ["Выбрать преподавателя"],
    ["Календарь", "Автоотправка"],
]
ALIASES = {
    "сегодня": "/today",
    "завтра": "/tomorrow",
    "на дату": "/date",
    "неделя": "/week",
    "другое расписание": "/preview",
    "выбрать группу": "/group",
    "выбрать преподавателя": "/teacher",
    "календарь": "/calendar",
    "получить ссылку": "/calendar link",
    "короткий формат": "/calendar short",
    "полный формат": "/calendar full",
    "отозвать ссылки": "/calendar revoke",
    "подтвердить отзыв": "/calendar confirm",
    "автоотправка": "/autopost",
    "включить автоотправку": "/autopost on",
    "выключить автоотправку": "/autopost off",
}


@dataclass(frozen=True)
class Conversation:
    chat_id: int
    user_id: int
    group: bool = False

    @property
    def scope(self) -> int | None:
        # Separate group chat IDs from user IDs in the existing bindings table.
        return 1 if self.group else None


class MaxBot:
    def __init__(
        self,
        api: MaxAPI,
        storage: Storage,
        schedules: ScheduleRepository,
        replacements: ReplacementRepository,
        numerator_week_start: dt.date,
        *,
        calendar_public_url: str = "",
        autopost_enabled: bool = True,
    ):
        self.api = api
        self.storage = storage
        self.schedules = schedules
        self.replacements = replacements
        self.numerator_week_start = numerator_week_start
        self.calendar_public_url = calendar_public_url
        self.autopost_enabled = autopost_enabled

    def handle(self, update: dict[str, Any], today: dt.date) -> None:
        update_type = update.get("update_type")
        if update_type == "bot_started":
            user = update.get("user") or {}
            if type(user.get("user_id")) is int and not user.get("is_bot"):
                self._menu(Conversation(user["user_id"], user["user_id"]))
            return
        if update_type != "message_created":
            return
        message = update.get("message") or {}
        recipient = message.get("recipient") or {}
        chat_type = recipient.get("chat_type")
        if chat_type not in {"dialog", "chat"}:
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
        chat_id = recipient.get("chat_id") if chat_type == "chat" else user_id
        if type(chat_id) is not int:
            return
        chat = Conversation(chat_id, user_id, group=chat_type == "chat")
        text = text.strip()
        if chat.group and not text.startswith("/"):
            return
        parts = ALIASES.get(text.casefold(), text).split(maxsplit=1)
        if not parts:
            return
        command = parts[0].casefold()
        argument = parts[1] if len(parts) == 2 else ""
        if command in {"/start", "/menu", "/help", "/setup"}:
            self._menu(chat)
        elif command in {"/group", "/teacher"}:
            self._select(chat, command, argument)
        elif command in {"/today", "/tomorrow"}:
            self._day(chat, today + dt.timedelta(days=int(command == "/tomorrow")))
        elif command in {"/date", "/preview"}:
            self._show_date(chat, command, argument)
        elif command == "/week":
            self._week(chat, today)
        elif command == "/calendar":
            self._calendar(chat, argument.casefold())
        elif command == "/autopost":
            self._autopost(chat, argument.casefold())

    def _send(
        self,
        chat: Conversation,
        text: str,
        *,
        buttons: list[list[str]] | None = None,
        formatted: bool = False,
    ) -> None:
        if chat.group and buttons:
            buttons = [[ALIASES[label.casefold()] for label in row] for row in buttons]
        self.api.send(
            chat.chat_id, text, buttons=buttons, formatted=formatted, group=chat.group
        )

    def _menu(self, chat: Conversation) -> None:
        binding = self.storage.get_binding(chat.chat_id, chat.scope)
        text = (
            f"Выбрано расписание: {binding['target_name']}."
            if binding
            else "Выберите группу или преподавателя."
        )
        self._send(chat, text, buttons=MENU)

    def _select(self, chat: Conversation, command: str, argument: str) -> None:
        snapshot = self.schedules.snapshot()
        if target := self._target(
            chat, command.removeprefix("/"), argument, snapshot, command
        ):
            target_type, target_name = target
            self.storage.set_binding(chat.chat_id, chat.scope, target_name, target_type)
            self._menu(chat)

    def _target(
        self,
        chat: Conversation,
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
            self._send(
                chat,
                f"{intro}Отправьте команду с названием группы, например {command} {example}.\n\n"
                + ", ".join(group.upper() for group in groups),
            )
            return None

        key = teacher_key(argument)
        if not key:
            self._send(chat, f"Отправьте {command} и фамилию преподавателя.")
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
        self._send(chat, text)
        return None

    def _show_date(self, chat: Conversation, command: str, argument: str) -> None:
        if command == "/preview":
            parts = argument.split(maxsplit=2)
            if len(parts) != 3 or parts[1].casefold() not in {"group", "teacher"}:
                self._send(
                    chat,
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
            self._send(chat, f"Укажите дату в формате ДД.ММ.ГГГГ после {command}.")
            return
        if command == "/date":
            self._day(chat, date)
            return
        snapshot = self.schedules.snapshot()
        kind = kind.casefold()
        prefix = f"/preview {raw_date} {kind}"
        if target := self._target(chat, kind, name, snapshot, prefix):
            self._send_day(chat, date, *target, snapshot)

    def _day(self, chat: Conversation, date: dt.date) -> None:
        binding = self.storage.get_binding(chat.chat_id, chat.scope)
        if not binding:
            self._menu(chat)
            return
        self._send_day(
            chat,
            date,
            binding["target_type"],
            binding["target_name"],
            self.schedules.snapshot(),
        )

    def _missing_target(self, chat: Conversation) -> None:
        self._send(
            chat,
            "Расписание изменилось. Выберите группу или преподавателя снова.",
            buttons=MENU,
        )

    def _send_day(
        self,
        chat: Conversation,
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
            self._missing_target(chat)
            return
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            RuntimeError,
            OverflowError,
        ):
            logger.exception("Could not calculate schedule")
            self._send(chat, "Не удалось получить расписание. Попробуйте позже.")
            return
        note = (
            None
            if item
            else "Файл замен на эту дату не найден — показано базовое расписание."
        )
        formatter = (
            format_teacher_schedule if target_type == "teacher" else format_schedule
        )
        self._send(chat, formatter(schedule, note), formatted=True)

    def _week(self, chat: Conversation, today: dt.date) -> None:
        binding = self.storage.get_binding(chat.chat_id, chat.scope)
        if not binding:
            self._menu(chat)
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
            self._missing_target(chat)
            return
        self._send(chat, "\n\n".join(days), formatted=True)

    def _calendar(self, chat: Conversation, action: str) -> None:
        if not self.calendar_public_url:
            self._send(chat, "Календарь пока не настроен на сервере.")
            return
        if action == "link":
            subscription = self.storage.calendar_subscription(
                chat.chat_id, chat.scope, chat.user_id
            )
            if subscription is None:
                self._send(
                    chat, "Сначала выберите группу или преподавателя.", buttons=MENU
                )
                return
            url = f"{self.calendar_public_url}/calendar/{subscription['token']}.ics"
            try:
                self.api.send(
                    chat.user_id,
                    f"Подписка на расписание «{subscription['target_name']}»\n{url}\n\n"
                    "Добавьте адрес как подписку в календарном приложении. "
                    "Ссылка закреплена за этим выбором и даёт доступ к расписанию.",
                    disable_link_preview=True,
                )
            except MaxAPIError as error:
                if not chat.group or error.status not in {403, 404}:
                    raise
                self._send(
                    chat,
                    "Откройте личный чат с ботом, нажмите «Старт» и повторите запрос.",
                )
                return
            if chat.group:
                self._send(chat, "Отправил ссылку в личный чат.")
        elif action in {"short", "full"}:
            self.storage.set_calendar_format(chat.user_id, action)
            label = "Короткий" if action == "short" else "Полный"
            self._send(chat, f"{label} формат включён для ваших подписок.")
        elif action == "revoke":
            self._send(
                chat,
                "Отозвать ваши личные ссылки, созданные в этом чате?",
                buttons=[["Подтвердить отзыв"], ["Календарь"]],
            )
        elif action == "confirm":
            count = self.storage.revoke_calendars(
                chat.chat_id, chat.scope, chat.user_id
            )
            self._send(chat, f"Отозвано ссылок: {count}.")
        else:
            self._send(
                chat,
                "Ссылка закрепляется за выбранной группой или преподавателем. "
                "Формат применяется ко всем вашим подпискам.",
                buttons=[
                    ["Получить ссылку"],
                    ["Короткий формат"],
                    ["Полный формат"],
                    ["Отозвать ссылки"],
                ],
            )

    def _autopost(self, chat: Conversation, action: str) -> None:
        if not self.autopost_enabled:
            self._send(chat, "Автоотправка отключена на сервере.")
            return
        binding = self.storage.get_binding(chat.chat_id, chat.scope)
        if binding is None:
            self._send(chat, "Сначала выберите группу или преподавателя.", buttons=MENU)
            return
        if action in {"on", "off"}:
            self.storage.set_autopost(
                chat.chat_id,
                chat.scope,
                action == "on",
                expected_target=(binding["target_type"], binding["target_name"]),
            )
            binding = self.storage.get_binding(chat.chat_id, chat.scope)
        enabled = bool(binding and binding["autopost"])
        self._send(
            chat,
            "Автоотправка включена. Бот пришлёт расписание, когда появится файл замен на завтра."
            if enabled
            else "Автоотправка выключена.",
            buttons=[
                ["Выключить автоотправку" if enabled else "Включить автоотправку"]
            ],
        )


def _refresh_schedule(config: Config, schedules: ScheduleRepository) -> None:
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


def _process_update(bot: MaxBot, update: dict[str, Any], timezone: dt.tzinfo) -> None:
    try:
        bot.handle(update, dt.datetime.now(timezone).date())
    except MaxAPIError as error:
        if error.status in {401, 405}:
            raise
        logger.warning("MAX rejected a reply: %s", error)
        if error.status == 429:
            time.sleep(1)
    except (OSError, http.client.HTTPException, TypeError, ValueError, OverflowError):
        logger.exception("Could not handle MAX update")


def run(config: Config) -> None:
    timezone = ZoneInfo(config.timezone)
    storage = Storage(config.data_dir)
    schedules = ScheduleRepository(storage, config.schedule_url)
    replacements = ReplacementRepository(config.replacements_url)
    api = MaxAPI(config.token)
    bot = MaxBot(
        api,
        storage,
        schedules,
        replacements,
        config.numerator_week_start,
        calendar_public_url=config.calendar_public_url,
        autopost_enabled=config.autopost_enabled,
    )
    autopost = AutopostService(
        storage, schedules, replacements, api, config.numerator_week_start
    )

    def validate_semester() -> None:
        if schedules.cache.get("semester_key") != config.expected_semester:
            raise ValueError("Cached schedule is from a different semester")

    calendar = CalendarService(
        config, storage, schedules, replacements, timezone, validate_semester
    )
    _refresh_schedule(config, schedules)
    validate_semester()
    storage.cleanup_autopost_history()
    try:
        api.register_commands(COMMANDS)
    except (
        MaxAPIError,
        OSError,
        http.client.HTTPException,
        TypeError,
        ValueError,
    ) as error:
        if isinstance(error, MaxAPIError) and error.status == 401:
            raise
        logger.exception("Could not register MAX commands")
    webhook = (
        Webhook(storage, config.webhook_port, config.webhook_secret)
        if config.webhook_url
        else None
    )
    marker = None
    next_refresh = time.monotonic() + config.refresh_interval_minutes * 60
    next_autopost = 0.0
    retry_delay = 1
    try:
        calendar.start()
        if webhook:
            webhook.start()
            logger.info("MAX webhook listening on 127.0.0.1:%s", webhook.port)
        while True:
            now = time.monotonic()
            if now >= next_refresh:
                _refresh_schedule(config, schedules)
                next_refresh = time.monotonic() + config.refresh_interval_minutes * 60
            if config.autopost_enabled and now >= next_autopost:
                try:
                    autopost.run(dt.datetime.now(timezone))
                except (OSError, http.client.HTTPException, ValueError, RuntimeError):
                    logger.exception(
                        "Could not check replacements for automatic delivery"
                    )
                next_autopost = time.monotonic() + config.replacement_check_minutes * 60

            if webhook:
                if delivery := webhook.receive(timeout=1):
                    event_id, update = delivery
                    _process_update(bot, update, timezone)
                    webhook.complete(event_id)
                continue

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
                _process_update(bot, update, timezone)
            marker = next_marker
    finally:
        if webhook:
            webhook.close()
        calendar.close()
