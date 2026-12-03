from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from app.announcement_service import (
    Announcement,
    AnnouncementRepository,
    parse_announcement,
)
from app.autopost import AutopostService
from app.max_api import MaxAPIError
from app.max_bot import Conversation, MaxBot
from app.replacement_service import ReplacementRepository
from app.schedule_service import ScheduleRepository
from app.storage import Storage

SAMPLE_HTML = """
<div class="gw-breaking-news">
    <div class="gw-breaking-news__wrapper gw-breaking-news__wrapper_alert">
        <a href="javascript:void(0);" class="gw-breaking-news__link" data-micromodal-trigger="gw-breaking-news--7">
            День открытых дверей
            <span class="gw-icon"><svg><use xlink:href="#arrow"></use></svg></span>
        </a>
    </div>
</div>
<div class="gw-modal js-gw-modal" id="gw-breaking-news--7" aria-hidden="true">
    <div class="gw-modal__overlay">
        <div class="gw-modal__content">
            <div class="gw-modal__header">
                <h3 class="gw-modal__title">День открытых дверей</h3>
            </div>
            <div class="gw-modal__body">
                <div class="gw-last-child-mb0">
                    <p>Приглашаем абитуриентов и родителей 15 мая в 11:00.</p>
                    <p>Подробности на <a href="/abiturientam">странице приёмной комиссии</a>.</p>
                </div>
            </div>
        </div>
    </div>
</div>
"""

IGNORED_HTML = """
<div class="gw-breaking-news">
    <a href="javascript:void(0);" class="gw-breaking-news__link" data-micromodal-trigger="gw-breaking-news--5">
        Знаток расписания
    </a>
</div>
<div class="gw-modal" id="gw-breaking-news--5">
    <div class="gw-modal__header"><h3 class="gw-modal__title">Знаток расписания</h3></div>
    <div class="gw-modal__body"><p>С 1 декабря работает бот расписания.</p></div>
</div>
"""


class FakeAnnouncements(AnnouncementRepository):
    def __init__(self, announcement: Announcement | None = None) -> None:
        super().__init__(url="https://sask64.gosuslugi.ru/")
        self.current = announcement

    def fetch(self) -> Announcement | None:
        return self.current


class FakeMaxAPI:
    def __init__(self) -> None:
        self.messages: list[tuple[int, bool, bool, str]] = []
        self.failures: dict[int, int] = {}

    def send(
        self,
        recipient_id: int,
        text: str,
        *,
        buttons: list[list[str]] | None = None,
        formatted: bool = False,
        group: bool = False,
        disable_link_preview: bool = False,
    ) -> None:
        if recipient_id in self.failures:
            raise MaxAPIError(self.failures[recipient_id])
        self.messages.append((recipient_id, group, formatted, text))


class AnnouncementTests(unittest.TestCase):
    def test_parse_modal_announcement_and_links(self) -> None:
        parsed = parse_announcement(SAMPLE_HTML)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.title, "День открытых дверей")
        self.assertIn(
            "Приглашаем абитуриентов и родителей 15 мая в 11:00.", parsed.body
        )
        self.assertIn(
            "странице приёмной комиссии (https://sask64.gosuslugi.ru/abiturientam)",
            parsed.body,
        )
        self.assertEqual(parsed.url, "")

    def test_parse_ignores_default_znatok_banner(self) -> None:
        self.assertIsNone(parse_announcement(IGNORED_HTML))
        unfiltered = parse_announcement(IGNORED_HTML, ignored_titles=())
        self.assertIsNotNone(unfiltered)
        assert unfiltered is not None
        self.assertEqual(unfiltered.title, "Знаток расписания")

    def test_parse_direct_link_banner_without_modal(self) -> None:
        html_text = """
        <div class="gw-breaking-news">
            <a href="/news/open-day" class="gw-breaking-news__link">День открытых дверей</a>
        </div>
        """
        parsed = parse_announcement(html_text)
        self.assertEqual(
            parsed,
            Announcement(
                title="День открытых дверей",
                body="",
                url="https://sask64.gosuslugi.ru/news/open-day",
            ),
        )

    def test_parse_returns_none_when_no_banner(self) -> None:
        self.assertIsNone(
            parse_announcement("<html><body><p>Обычная страница</p></body></html>")
        )

    def test_autopost_announcements_sends_once_and_updates_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp))
            storage.set_binding(100, None, "11 ис", "group")
            storage.set_autopost(100, None, True)
            storage.set_binding(200, 1, "12 ис", "group")
            storage.set_autopost(200, 1, True)
            storage.set_binding(300, None, "13 ис", "group")  # autopost disabled

            api = FakeMaxAPI()
            repo = FakeAnnouncements(
                Announcement("День открытых дверей", "Приходите 15 мая в 11:00.")
            )
            service = AutopostService(
                storage,
                ScheduleRepository(storage, "https://disk.yandex.ru/d/test"),
                ReplacementRepository("https://disk.yandex.ru/d/test"),
                api,  # type: ignore[arg-type]
                dt.date(2026, 8, 31),
                announcements=repo,
            )

            service.run_announcements()
            self.assertEqual(len(api.messages), 2)
            self.assertEqual(api.messages[0][0], 100)
            self.assertFalse(api.messages[0][1])
            self.assertTrue(api.messages[0][2])
            self.assertIn("День открытых дверей", api.messages[0][3])
            self.assertIn("Приходите 15 мая в 11:00.", api.messages[0][3])
            self.assertEqual(api.messages[1][0], 200)
            self.assertTrue(api.messages[1][1])
            self.assertEqual(storage.get_announcement(), repo.current)

            # Same announcement -> no duplicate messages
            service.run_announcements()
            self.assertEqual(len(api.messages), 2)

            # Updated announcement -> sends again
            repo.current = Announcement("День открытых дверей", "Новое время: 12:00.")
            service.run_announcements()
            self.assertEqual(len(api.messages), 4)
            self.assertIn("Новое время: 12:00.", api.messages[2][3])

            # Cleared announcement -> removed from storage
            repo.current = None
            service.run_announcements()
            self.assertIsNone(storage.get_announcement())

    def test_autopost_announcements_disables_after_repeated_403(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp))
            storage.set_binding(100, None, "11 ис", "group")
            storage.set_autopost(100, None, True)
            api = FakeMaxAPI()
            api.failures[100] = 403
            repo = FakeAnnouncements(Announcement("Важно", "Текст объявления"))
            service = AutopostService(
                storage,
                ScheduleRepository(storage, "https://disk.yandex.ru/d/test"),
                ReplacementRepository("https://disk.yandex.ru/d/test"),
                api,  # type: ignore[arg-type]
                dt.date(2026, 8, 31),
                announcements=repo,
            )

            for _ in range(3):
                service.run_announcements()

            binding = storage.get_binding(100, None)
            self.assertIsNotNone(binding)
            assert binding is not None
            self.assertEqual(binding["autopost"], 0)

    def test_menu_includes_active_announcement_full_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp))
            storage.set_binding(100, None, "11 ис", "group")
            storage.set_announcement(
                Announcement(
                    "День открытых дверей",
                    "Полный текст объявления для студентов и абитуриентов.",
                )
            )
            api = FakeMaxAPI()
            bot = MaxBot(
                api,  # type: ignore[arg-type]
                storage,
                ScheduleRepository(storage, "https://disk.yandex.ru/d/test"),
                ReplacementRepository("https://disk.yandex.ru/d/test"),
                dt.date(2026, 8, 31),
            )

            bot._menu(Conversation(100, 100))
            self.assertEqual(len(api.messages), 1)
            menu_text = api.messages[0][3]
            self.assertIn("Выбрано расписание: 11 ис.", menu_text)
            self.assertIn("📢 День открытых дверей", menu_text)
            self.assertIn(
                "Полный текст объявления для студентов и абитуриентов.", menu_text
            )


if __name__ == "__main__":
    unittest.main()
