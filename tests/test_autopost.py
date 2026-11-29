from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from app.autopost import AutopostService
from app.max_api import MaxAPIError
from app.replacement_service import ReplacementRepository
from app.schedule_service import ScheduleRepository
from app.storage import Storage

NOW = dt.datetime(2026, 9, 1, 12, tzinfo=dt.timezone.utc)
TOMORROW = "2026-09-02"
WEEK_START = dt.date(2026, 8, 31)
TEACHER = "Иванов И. И."


class FakeReplacements(ReplacementRepository):
    def __init__(self) -> None:
        self.item = {"name": "Замены 02.09.2026.docx"}
        self.by_group = {
            "11 ис": [{"pair": "1", "to": "Первый предмет", "room": "101"}],
            "12 ис": [{"pair": "2", "to": "Второй предмет", "room": "102"}],
        }
        self.requested_dates: list[dt.date] = []

    def find_for_date(self, target_date: dt.date) -> dict | None:
        self.requested_dates.append(target_date)
        return self.item

    def replacements_for_item(self, item: dict) -> dict:
        return self.by_group


class FakeMaxAPI:
    def __init__(self) -> None:
        self.messages: list[tuple[int, bool, bool, str]] = []
        self.failures: dict[int, int] = {}

    def send(
        self,
        recipient_id: int,
        text: str,
        *,
        formatted: bool = False,
        group: bool = False,
    ) -> None:
        if recipient_id in self.failures:
            raise MaxAPIError(self.failures[recipient_id])
        self.messages.append((recipient_id, group, formatted, text))


class AutopostTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Storage(Path(directory.name))
        self.storage.save_cache(
            {
                "groups": {
                    "11 ис": {
                        "course": 1,
                        "days": {
                            "среда": {
                                "числитель": [
                                    {
                                        "pair": 3,
                                        "teacher": TEACHER,
                                        "subject": "Базовый предмет",
                                        "room": "103",
                                    },
                                ],
                            },
                        },
                    },
                    "12 ис": {"course": 1, "days": {}},
                },
            },
        )
        self.replacements = FakeReplacements()
        self.api = FakeMaxAPI()
        self.service = AutopostService(
            self.storage,
            ScheduleRepository(self.storage, "unused"),
            self.replacements,
            self.api,
            WEEK_START,
        )

    def subscribe(
        self,
        recipient: int,
        thread_id: int = 0,
        name: str = "11 ис",
        kind: str = "group",
    ) -> None:
        self.storage.set_binding(recipient, thread_id, name, kind)
        self.storage.set_autopost(recipient, thread_id, True)

    def test_personal_and_group_bindings_with_same_id_get_distinct_schedules(
        self,
    ) -> None:
        self.subscribe(1, name=TEACHER, kind="teacher")
        self.subscribe(1, 1)
        self.service.run(NOW)
        messages = {
            (recipient, group, formatted): text
            for recipient, group, formatted, text in self.api.messages
        }
        self.assertEqual(len(self.api.messages), 2)
        self.assertIn("Базовый предмет", messages[1, False, True])
        self.assertIn(f"Преподаватель: <b>{TEACHER}</b>", messages[1, False, True])
        self.assertIn("Группа: <b>11 ИС</b>", messages[1, True, True])
        self.assertIn("Первый предмет", messages[1, True, True])

    def test_teacher_only_in_tomorrows_replacements_receives_schedule(self) -> None:
        replacement_teacher = "Петров П. П."
        self.subscribe(1, name=replacement_teacher, kind="teacher")
        self.replacements.by_group["11 ис"] = [
            {
                "pair": "1",
                "to": f"{replacement_teacher} (Занятие по замене)",
                "room": "101",
            }
        ]

        self.service.run(NOW)

        self.assertEqual(len(self.api.messages), 1)
        self.assertIn("Занятие по замене", self.api.messages[0][3])

    def test_only_changed_output_is_sent_again(self) -> None:
        self.subscribe(1)
        self.subscribe(2, 1, "12 ис")
        self.service.run(NOW)
        self.service.run(NOW)
        self.assertEqual(len(self.api.messages), 2)

        self.replacements.by_group["12 ис"][0]["to"] = "Новый предмет"
        self.service.run(NOW)
        self.assertEqual(len(self.api.messages), 3)
        self.assertEqual(self.api.messages[-1][:3], (2, True, True))
        self.assertIn("Новый предмет", self.api.messages[-1][3])

    def test_waits_for_tomorrows_replacements_docx(self) -> None:
        self.subscribe(1)
        self.replacements.item = None
        self.service.run(NOW)
        self.assertEqual(self.replacements.requested_dates, [dt.date(2026, 9, 2)])
        self.assertEqual(self.api.messages, [])

    def test_skips_sunday(self) -> None:
        self.subscribe(1)
        self.service.run(dt.datetime(2026, 9, 5, 12, tzinfo=dt.timezone.utc))
        self.assertEqual(self.replacements.requested_dates, [])
        self.assertEqual(self.api.messages, [])

    def test_saturday_is_delivered(self) -> None:
        self.subscribe(1)
        self.service.run(dt.datetime(2026, 9, 4, 12, tzinfo=dt.timezone.utc))
        self.assertEqual(self.replacements.requested_dates, [dt.date(2026, 9, 5)])
        self.assertIn("на субботу 5 сентября", self.api.messages[0][3])

    def test_permanent_errors_disable_only_affected_recipients(self) -> None:
        self.subscribe(1)
        self.subscribe(2, 1)
        self.subscribe(3)
        self.api.failures = {1: 403, 2: 404}
        with self.assertLogs("app.autopost", level="ERROR"):
            for _ in range(3):
                self.service.run(NOW)
        self.assertEqual([row[0] for row in self.api.messages], [3])
        for recipient, thread_id in ((1, 0), (2, 1)):
            with self.subTest(recipient=recipient):
                self.assertEqual(
                    self.storage.get_binding(recipient, thread_id)["autopost"], 0
                )
                self.assertIsNone(
                    self.storage.autopost_fingerprint(
                        recipient, thread_id, "11 ис", TOMORROW
                    )
                )

    def test_transient_errors_retry_and_record_only_successful_deliveries(self) -> None:
        self.subscribe(1)
        self.subscribe(2, 1)
        self.subscribe(3)
        self.api.failures = {1: 429, 2: 503}
        with self.assertLogs("app.autopost", level="ERROR"):
            for _ in range(3):
                self.service.run(NOW)
        self.assertEqual([row[0] for row in self.api.messages], [3])
        for recipient, thread_id in ((1, 0), (2, 1)):
            with self.subTest(recipient=recipient):
                self.assertEqual(
                    self.storage.get_binding(recipient, thread_id)["autopost"], 1
                )
                self.assertEqual(
                    self.storage.get_binding(recipient, thread_id)["autopost_failures"],
                    0,
                )
                self.assertIsNone(
                    self.storage.autopost_fingerprint(
                        recipient, thread_id, "11 ис", TOMORROW
                    )
                )

        self.api.failures.clear()
        self.service.run(NOW)
        self.assertCountEqual([row[0] for row in self.api.messages], [1, 2, 3])

    def test_missing_target_does_not_stop_other_recipients(self) -> None:
        self.subscribe(1, name="13 ис")
        self.subscribe(2, name="Неизвестный Н. Н.", kind="teacher")
        self.subscribe(3)
        with self.assertLogs("app.autopost", level="WARNING"):
            self.service.run(NOW)
        self.assertEqual([row[0] for row in self.api.messages], [3])
