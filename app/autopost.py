from __future__ import annotations

import datetime as dt
import hashlib
import logging
import sqlite3

from .announcement_service import AnnouncementRepository, format_announcement
from .logging_config import safe_traceback
from .max_api import MaxAPI, MaxAPIError
from .replacement_service import ReplacementRepository
from .schedule_calculator import schedule_for_target
from .schedule_formatter import format_schedule, format_teacher_schedule
from .schedule_service import ScheduleRepository
from .storage import Storage
from .teacher_schedule import available_teachers, teacher_key

logger = logging.getLogger(__name__)


class AutopostService:
    def __init__(
        self,
        storage: Storage,
        schedules: ScheduleRepository,
        replacements: ReplacementRepository,
        api: MaxAPI,
        numerator_week_start: dt.date,
        announcements: AnnouncementRepository | None = None,
    ) -> None:
        self.storage = storage
        self.schedules = schedules
        self.replacements = replacements
        self.api = api
        self.numerator_week_start = numerator_week_start
        self.announcements = announcements

    def run(self, now: dt.datetime) -> None:
        target_date = now.date() + dt.timedelta(days=1)
        if target_date.weekday() == 6:
            return
        bindings = self.storage.autopost_bindings()
        if not bindings:
            return
        replacement_item = self.replacements.find_for_date(target_date)
        if replacement_item is None:
            return

        replacements_by_group = self.replacements.replacements_for_item(
            replacement_item
        )
        snapshot = self.schedules.snapshot()
        teachers = (
            {teacher_key(name) for name in available_teachers(snapshot)}
            if any(binding["target_type"] == "teacher" for binding in bindings)
            else set()
        )
        messages: dict[tuple[str, str], str | None] = {}
        for binding in bindings:
            kind, name = binding["target_type"], binding["target_name"]
            key = (kind, name)
            if key not in messages:
                messages[key] = None
                try:
                    schedule = schedule_for_target(
                        snapshot,
                        kind,
                        name,
                        target_date,
                        self.numerator_week_start,
                        replacements_by_group,
                    )
                    if (
                        kind == "teacher"
                        and teacher_key(name) not in teachers
                        and not (schedule["pairs"] or schedule["changes"])
                    ):
                        logger.warning(
                            "Autopost teacher no longer in schedule: %s", name
                        )
                        continue
                    formatter = (
                        format_teacher_schedule
                        if kind == "teacher"
                        else format_schedule
                    )
                    messages[key] = formatter(schedule)
                except Exception as error:  # noqa: BLE001 - Isolate each schedule target.
                    logger.error(
                        "Autopost calculation failed for %s %s error_type=%s traceback=%s",
                        kind,
                        name,
                        type(error).__name__,
                        safe_traceback(error.__traceback__),
                    )
            message = messages[key]
            if message is None:
                continue
            try:
                self._send_binding(binding, target_date.isoformat(), message)
            except Exception as error:  # noqa: BLE001 - Isolate each MAX recipient.
                logger.error(
                    "Autopost failed chat_id=%s thread_id=%s error_type=%s status=%s traceback=%s",
                    binding["chat_id"],
                    binding["thread_id"],
                    type(error).__name__,
                    error.status if isinstance(error, MaxAPIError) else None,
                    safe_traceback(error.__traceback__),
                )

    def _deliver_message(self, binding: sqlite3.Row, message: str) -> None:
        chat_id, thread_id = binding["chat_id"], binding["thread_id"]
        try:
            if thread_id:
                self.api.send(chat_id, message, formatted=True, group=True)
            else:
                self.api.send(chat_id, message, formatted=True)
        except MaxAPIError as error:
            if error.status in {403, 404}:
                disabled = self.storage.record_autopost_failure(
                    chat_id, thread_id, str(error)
                )
                if disabled:
                    logger.warning(
                        "Autopost disabled chat_id=%s thread_id=%s status=%s",
                        chat_id,
                        thread_id,
                        error.status,
                    )
            raise

    def run_announcements(self, *, send: bool = True) -> None:
        if self.announcements is None:
            return
        announcement = self.announcements.fetch()
        self.storage.set_announcement(announcement)
        if not send or announcement is None:
            return
        bindings = self.storage.autopost_bindings()
        if not bindings:
            return
        message = format_announcement(announcement, html_format=True)
        fingerprint = announcement.fingerprint
        for binding in bindings:
            chat_id, thread_id = binding["chat_id"], binding["thread_id"]
            if fingerprint == self.storage.announcement_fingerprint(chat_id, thread_id):
                if binding["autopost_failures"] or binding["autopost_last_error"]:
                    self.storage.record_autopost_success(chat_id, thread_id)
                continue
            try:
                self._deliver_message(binding, message)
            except Exception as error:  # noqa: BLE001 - Isolate each MAX recipient.
                logger.error(
                    "Announcement autopost failed chat_id=%s thread_id=%s error_type=%s status=%s traceback=%s",
                    chat_id,
                    thread_id,
                    type(error).__name__,
                    error.status if isinstance(error, MaxAPIError) else None,
                    safe_traceback(error.__traceback__),
                )
                continue
            self.storage.mark_announcement_sent(chat_id, thread_id, fingerprint)
            logger.info(
                "Announcement autopost sent chat_id=%s thread_id=%s",
                chat_id,
                thread_id,
            )
            if binding["autopost_failures"] or binding["autopost_last_error"]:
                self.storage.record_autopost_success(chat_id, thread_id)

    def _send_binding(self, binding: sqlite3.Row, date_key: str, message: str) -> None:
        chat_id, thread_id = binding["chat_id"], binding["thread_id"]
        kind, name = binding["target_type"], binding["target_name"]
        fingerprint = "schedule:" + hashlib.sha256(message.encode("utf-8")).hexdigest()
        previous = self.storage.autopost_fingerprint(
            chat_id, thread_id, name, date_key, kind
        )
        if fingerprint != previous:
            self._deliver_message(binding, message)
            self.storage.mark_autopost(
                chat_id, thread_id, name, date_key, fingerprint, kind
            )
            logger.info(
                "Autopost sent chat_id=%s thread_id=%s target=%s:%s date=%s",
                chat_id,
                thread_id,
                kind,
                name,
                date_key,
            )
        if binding["autopost_failures"] or binding["autopost_last_error"]:
            self.storage.record_autopost_success(chat_id, thread_id)
