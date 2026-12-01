import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.max_api import CallbackButton, MaxAPI
from app.max_bot import MaxBot
from app.schedule_service import ScheduleSnapshot
from app.storage import Storage


def message(text, user_id=7, chat_type="dialog", chat_id=90):
    return {
        "update_type": "message_created",
        "message": {
            "sender": {"user_id": user_id, "is_bot": False},
            "recipient": {"chat_type": chat_type, "chat_id": chat_id},
            "body": {"text": text},
        },
    }


def callback(payload, user_id=7, chat_type="dialog", chat_id=90):
    return {
        "update_type": "message_callback",
        "callback": {
            "callback_id": "press.1",
            "user": {"user_id": user_id, "is_bot": False},
            "payload": payload,
        },
        "message": {
            "sender": {"user_id": 1, "is_bot": True},
            "recipient": {"chat_type": chat_type, "chat_id": chat_id},
            "body": {"mid": "menu.1"},
        },
    }


class MaxAPITests(unittest.TestCase):
    @patch("app.max_api.http.client.HTTPSConnection")
    def test_updates_and_message_use_max_api(self, connection_type):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.side_effect = [
            b'{"marker": 44, "updates": []}',
            b'{"message": {}}',
        ]
        api = MaxAPI("test-token")
        self.assertEqual(api.updates(32), (44, []))
        api.send(7, "Меню", buttons=[["Сегодня", "Завтра"]])

        poll, send = connection.request.call_args_list
        self.assertEqual(poll.args[0], "GET")
        self.assertIn("marker=32", poll.args[1])
        self.assertIn("timeout=30", poll.args[1])
        self.assertEqual(send.args, ("POST", "/messages?user_id=7"))
        self.assertEqual(send.kwargs["headers"]["Authorization"], "test-token")
        self.assertEqual(
            json.loads(send.kwargs["body"])["attachments"][0],
            {
                "type": "inline_keyboard",
                "payload": {
                    "buttons": [
                        [
                            {"type": "message", "text": "Сегодня"},
                            {"type": "message", "text": "Завтра"},
                        ]
                    ]
                },
            },
        )

    @patch("app.max_api.http.client.HTTPSConnection")
    def test_sends_native_callback_buttons_and_answers_the_click(self, connection_type):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.side_effect = [b'{"message": {}}', b'{"success": true}']
        api = MaxAPI("test-token")

        api.send(
            -90,
            "Выберите курс",
            buttons=[[CallbackButton("1 курс", "/pick saved groups 1")]],
            group=True,
        )
        api.answer_callback("press.1")

        send, answer = connection.request.call_args_list
        self.assertEqual(send.args, ("POST", "/messages?chat_id=-90"))
        self.assertEqual(
            json.loads(send.kwargs["body"])["attachments"][0]["payload"]["buttons"],
            [
                [
                    {
                        "type": "callback",
                        "text": "1 курс",
                        "payload": "/pick saved groups 1",
                    }
                ]
            ],
        )
        self.assertEqual(answer.args, ("POST", "/answers?callback_id=press.1"))

    @patch("app.max_api.http.client.HTTPSConnection")
    def test_callback_edit_replaces_text_keyboard_and_html(self, connection_type):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"success": true}'
        api = MaxAPI("test-token")

        api.answer_callback(
            "press.1",
            text="<b>Расписание</b>",
            buttons=[[CallbackButton("Меню", "/menu")]],
            formatted=True,
            disable_link_preview=True,
        )
        api.answer_callback("press.2", text="Готово")

        edit, edit_without_keyboard = connection.request.call_args_list
        self.assertEqual(
            edit.args,
            ("POST", "/answers?callback_id=press.1&disable_link_preview=true"),
        )
        edited = json.loads(edit.kwargs["body"])["message"]
        self.assertEqual(edited["text"], "<b>Расписание</b>")
        self.assertEqual(edited["format"], "html")
        self.assertEqual(
            edited["attachments"][0]["payload"]["buttons"],
            [[{"type": "callback", "text": "Меню", "payload": "/menu"}]],
        )
        self.assertEqual(
            json.loads(edit_without_keyboard.kwargs["body"])["message"]["attachments"],
            [],
        )

    @patch("app.max_api.http.client.HTTPSConnection")
    def test_rejects_invalid_update_page(self, connection_type):
        response = connection_type.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"marker": 44, "updates": null}'
        with self.assertRaisesRegex(TypeError, "Invalid MAX update page"):
            MaxAPI("test-token").updates(None)

    @patch("app.max_api.http.client.HTTPSConnection")
    def test_splits_long_schedule_without_broken_html(self, connection_type):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"message": {}}'
        api = MaxAPI("test-token")
        api.send(7, "<b>" + "а" * 3900 + "</b>\n" + "б" * 200, formatted=True)
        bodies = [
            json.loads(call.kwargs["body"])
            for call in connection.request.call_args_list
        ]
        self.assertEqual(bodies, [{"text": "а" * 3900}, {"text": "б" * 200}])


class MaxBotTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.storage = Storage(Path(directory))
        snapshot = ScheduleSnapshot(
            {
                "groups": {
                    "11 арх": {
                        "course": 1,
                        "days": {
                            "понедельник": {
                                "числитель": [
                                    {
                                        "pair": 1,
                                        "teacher": "Иванов И. И.",
                                        "subject": "Рисунок",
                                        "room": "101",
                                    },
                                ]
                            }
                        },
                    },
                }
            }
        )
        self.schedules = Mock()
        self.schedules.snapshot.return_value = snapshot
        self.replacements = Mock()
        self.replacements.recent_teachers.return_value = []
        self.replacements.find_for_date.return_value = None
        self.api = Mock()
        self.today = dt.date(2026, 10, 12)
        self.bot = MaxBot(
            self.api, self.storage, self.schedules, self.replacements, self.today
        )

    def test_start_offers_menu(self):
        self.bot.handle(
            {"update_type": "bot_started", "user": {"user_id": 7}}, self.today
        )
        self.assertEqual(self.api.send.call_args.args[0], 7)
        self.assertEqual(self.menu_button("Сегодня").payload, "/today")

    def menu_button(self, label):
        return next(
            button
            for row in self.menu_reply().kwargs["buttons"]
            for button in row
            if button.text == label
        )

    def menu_reply(self):
        return self.api.answer_callback.call_args or self.api.send.call_args

    def click(self, label, **chat):
        self.bot.handle(callback(self.menu_button(label).payload, **chat), self.today)

    def test_click_on_deleted_message_is_acknowledged_without_an_action(self):
        event = callback("/group")
        event["message"] = None
        self.bot.handle(event, self.today)
        self.api.answer_callback.assert_called_once_with("press.1")
        self.api.send.assert_not_called()

    def test_group_can_be_selected_by_course_buttons_in_group_chat(self):
        chat = {"chat_type": "chat", "chat_id": -90}
        self.bot.handle(message("/start", **chat), self.today)
        self.click("Выбрать группу", **chat)
        self.click("1 курс", **chat)
        self.click("11 АРХ", **chat)
        self.assertEqual(self.storage.get_binding(-90, 1)["target_name"], "11 арх")
        self.assertIsNone(self.storage.get_binding(7, None))
        self.assertEqual(self.api.answer_callback.call_count, 3)
        self.assertEqual(self.api.send.call_count, 1)
        self.assertIn("11 арх", self.menu_reply().kwargs["text"])

    def test_teacher_button_selects_a_teacher_from_a_later_page(self):
        self.replacements.recent_teachers.return_value = [
            f"Александров{letter} И. И." for letter in "абвгдежзиклмнопр"
        ]
        self.bot.handle(message("/start"), self.today)
        self.click("Выбрать преподавателя")
        self.click("Далее")
        self.click("Иванов И. И.")
        self.assertEqual(
            self.storage.get_binding(7, None)["target_name"], "Иванов И. И."
        )
        self.assertEqual(self.storage.get_binding(7, None)["target_type"], "teacher")

    def test_preview_uses_buttons_to_pick_a_date_without_changing_the_binding(self):
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.click("Другое расписание")
        self.click("Преподаватель")
        self.click("Иванов И. И.")
        self.click("Пн 12.10")
        reply = self.menu_reply().kwargs["text"]
        self.assertIn("Преподаватель:", reply)
        self.assertIn("Рисунок", reply)
        self.assertEqual(self.storage.get_binding(7, None)["target_type"], "group")

    def test_saved_date_picker_runs_without_commands(self):
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.click("На дату")
        self.storage.set_binding(7, None, "Иванов И. И.", "teacher")
        self.click("Пн 12.10")
        reply = self.menu_reply().kwargs["text"]
        self.assertIn("Группа:", reply)
        self.assertIn("Рисунок", reply)
        self.assertEqual(self.storage.get_binding(7, None)["target_type"], "teacher")

    def test_autopost_button_cannot_change_a_new_shared_selection(self):
        chat = {"chat_type": "chat", "chat_id": -90}
        self.bot.handle(message("/group 11 АРХ", **chat), self.today)
        self.click("Автоотправка", **chat)
        old_button = self.menu_button("Включить автоотправку")
        self.storage.set_binding(-90, 1, "Иванов И. И.", "teacher")

        self.bot.handle(callback(old_button.payload, **chat), self.today)

        self.assertEqual(self.storage.autopost_bindings(), [])
        self.assertIn("Расписание изменилось", self.menu_reply().kwargs["text"])

    def test_group_calendar_button_edits_menu_without_exposing_personal_link(self):
        self.bot.calendar_public_url = "https://bot.example.org"
        chat = {"chat_type": "chat", "chat_id": -90}
        self.bot.handle(message("/group 11 АРХ", **chat), self.today)
        self.click("Календарь", **chat)
        self.api.send.reset_mock()

        self.click("Получить ссылку", **chat)

        self.api.send.assert_called_once()
        self.assertEqual(self.api.send.call_args.args[0], 7)
        self.assertIn("/calendar/", self.api.send.call_args.args[1])
        self.assertIn("личный чат", self.menu_reply().kwargs["text"])
        self.assertNotIn("/calendar/", self.menu_reply().kwargs["text"])

    def test_private_calendar_button_edits_menu_and_disables_link_preview(self):
        self.bot.calendar_public_url = "https://bot.example.org"
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.click("Календарь")
        self.api.send.reset_mock()

        self.click("Получить ссылку")

        self.api.send.assert_not_called()
        self.assertIn("/calendar/", self.menu_reply().kwargs["text"])
        self.assertTrue(self.menu_reply().kwargs["disable_link_preview"])

    def test_long_schedule_uses_pages_in_the_same_message(self):
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.api.send.reset_mock()
        long_text = "<b>" + "а" * 3900 + "</b>\n" + "б" * 150
        with patch("app.max_bot.format_schedule", return_value=long_text):
            self.bot.handle(callback("/today"), self.today)
            self.assertEqual(self.menu_reply().kwargs["text"], "а" * 3900)
            self.click("Далее")
            self.assertEqual(self.menu_reply().kwargs["text"], "б" * 150)
            self.click("Назад")
            self.assertEqual(self.menu_reply().kwargs["text"], "а" * 3900)

        self.api.send.assert_not_called()

    def test_group_selection_persists_and_applies_replacement(self):
        self.bot.handle(message("/group 11АРХ"), self.today)
        self.assertEqual(
            Storage(self.storage.data_dir).get_binding(7, None)["target_name"], "11 арх"
        )
        self.replacements.find_for_date.return_value = {"name": "12.10.2026.docx"}
        self.replacements.replacements_for_item.return_value = {
            "11 арх": [
                {
                    "pair": "I",
                    "group": "11 АРХ",
                    "from": "",
                    "to": "Петров П.П. (Живопись)",
                    "room": "102",
                }
            ]
        }
        self.bot.handle(message("Сегодня"), self.today)
        reply = self.api.send.call_args.args[1]
        self.assertIn("Живопись", reply)
        self.assertIn("ЗАМЕНА", reply)

    def test_teacher_search_and_tomorrow(self):
        self.bot.handle(message("/teacher иванов"), self.today)
        self.assertEqual(self.storage.get_binding(7, None)["target_type"], "teacher")
        self.bot.handle(message("/tomorrow"), self.today - dt.timedelta(days=1))
        self.replacements.find_for_date.assert_called_once_with(self.today)
        self.assertIn("Рисунок", self.api.send.call_args.args[1])
        self.assertIn("Файл замен", self.api.send.call_args.args[1])

    def test_group_selection_is_shared_but_does_not_override_private_selection(self):
        chat = {"chat_type": "chat", "chat_id": 7}
        self.bot.handle(message("/group 11 АРХ", **chat), self.today)
        self.assertIsNone(self.storage.get_binding(7, None))
        self.bot.handle(message("/today", user_id=8, **chat), self.today)
        self.assertIn("Рисунок", self.api.send.call_args.args[1])
        self.assertTrue(self.api.send.call_args.kwargs["group"])
        self.bot.handle(message("/today", user_id=8), self.today)
        self.assertIn("Выберите", self.api.send.call_args.args[1])

    def test_group_calendar_link_goes_only_to_requester(self):
        self.bot.calendar_public_url = "https://calendar.example.org"
        chat = {"chat_type": "chat", "chat_id": -90}
        self.bot.handle(message("/group 11 АРХ", **chat), self.today)
        self.api.reset_mock()
        self.bot.handle(message("/calendar link", **chat), self.today)
        private, public = self.api.send.call_args_list
        self.assertEqual(private.args[0], 7)
        self.assertIn("https://calendar.example.org/calendar/", private.args[1])
        self.assertTrue(private.kwargs["disable_link_preview"])
        self.assertEqual(public.args[0], -90)
        self.assertTrue(public.kwargs["group"])
        self.assertNotIn("/calendar/", public.args[1])

        self.bot.handle(message("/calendar short", **chat), self.today)
        subscription = self.storage.calendar_subscription(-90, 1, 7)
        data = self.storage.calendar_feed_data(
            subscription["token"], self.today, self.today
        )
        self.assertEqual(data[0]["title_format"], "short")
        self.bot.handle(message("/calendar revoke", **chat), self.today)
        self.assertIsNotNone(
            self.storage.calendar_feed_data(
                subscription["token"], self.today, self.today
            )
        )
        self.bot.handle(message("/calendar confirm", **chat), self.today)
        self.assertIn("Отозвано ссылок: 1", self.api.send.call_args.args[1])
        self.assertIsNone(
            self.storage.calendar_feed_data(
                subscription["token"], self.today, self.today
            )
        )

    def test_autopost_toggle_is_scoped_to_the_shared_group(self):
        chat = {"chat_type": "chat", "chat_id": -90}
        self.bot.handle(message("/autopost on", **chat), self.today)
        self.assertEqual(self.storage.autopost_bindings(), [])
        self.bot.handle(message("/group 11 АРХ", **chat), self.today)
        self.bot.handle(message("/autopost on", **chat), self.today)
        self.assertEqual(
            [
                (row["chat_id"], row["thread_id"])
                for row in self.storage.autopost_bindings()
            ],
            [(-90, 1)],
        )
        self.bot.handle(message("/autopost off", **chat), self.today)
        self.assertEqual(self.storage.autopost_bindings(), [])

    def test_explicit_date_and_invalid_date(self):
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.bot.handle(message("/date 31.02.2026"), self.today)
        self.assertIn("ДД.ММ.ГГГГ", self.api.send.call_args.args[1])
        self.replacements.find_for_date.assert_not_called()
        self.bot.handle(message("/date 12.10.2026"), self.today)
        self.assertIn("Рисунок", self.api.send.call_args.args[1])
        self.replacements.find_for_date.assert_called_once_with(self.today)

    def test_preview_does_not_replace_saved_selection(self):
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.bot.handle(message("/preview 12.10.2026 teacher Иванов"), self.today)
        self.assertIn("Преподаватель:", self.api.send.call_args.args[1])
        self.assertEqual(self.storage.get_binding(7, None)["target_type"], "group")

    def test_week_shows_both_variants_without_replacements(self):
        self.bot.handle(message("/group 11 АРХ"), self.today)
        self.bot.handle(message("Неделя"), self.today)
        self.replacements.find_for_date.assert_not_called()
        reply = self.api.send.call_args.args[1]
        self.assertIn("Рисунок", reply)
        self.assertIn("З: —", reply)
        self.assertNotIn("Суббота", reply)

    def test_teacher_only_in_replacements_can_be_selected(self):
        self.replacements.recent_teachers.return_value = ["Петров П. П."]
        self.bot.handle(message("/teacher Петров"), self.today)
        self.assertEqual(
            self.storage.get_binding(7, None)["target_name"], "Петров П. П."
        )

    def test_ambiguous_preview_suggests_preview_commands(self):
        self.replacements.recent_teachers.return_value = ["Иванов П. П."]
        self.bot.handle(message("/preview 12.10.2026 teacher Иванов"), self.today)
        self.assertIn(
            "/preview 12.10.2026 teacher Иванов П. П.", self.api.send.call_args.args[1]
        )
        self.assertIsNone(self.storage.get_binding(7, None))

    def test_group_messages_use_explicit_commands(self):
        chat = {"chat_type": "chat", "chat_id": -90}
        self.bot.handle(message("/group 11 АРХ", **chat), self.today)
        self.assertEqual(self.menu_button("Завтра").payload, "/tomorrow")
        self.api.reset_mock()
        self.bot.handle(message("Завтра", **chat), self.today)
        self.api.send.assert_not_called()
        self.bot.handle(message("/tomorrow", **chat), self.today)
        self.api.send.assert_called_once()
