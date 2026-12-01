import datetime as dt
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.config import Config
from app.max_api import MaxAPI, MaxAPIError
from app.max_bot import run

WEBHOOK_URL = "https://bot.example.org/max/webhook"
SECRET = "example-test-secret"
ENV = {
    "MAX_BOT_TOKEN": "test-token",
    "NUMERATOR_WEEK_START": "2026-10-12",
    "MAX_WEBHOOK_URL": WEBHOOK_URL,
    "MAX_WEBHOOK_SECRET": SECRET,
}


class WebhookConfigTests(unittest.TestCase):
    @patch("app.config._load_env_file")
    def test_requires_https_without_explicit_port(self, _load_env):
        for url in (
            "http://bot.example.org/max/webhook",
            "https://bot.example.org:8443/max/webhook",
            "https://bot.example.org/max/webhook?secret=query",
            "https://bot.example.org/another-path",
        ):
            with (
                self.subTest(url=url),
                patch.dict(os.environ, {**ENV, "MAX_WEBHOOK_URL": url}, clear=True),
                self.assertRaisesRegex(ValueError, "MAX_WEBHOOK_URL"),
            ):
                Config.from_env()

    @patch("app.config._load_env_file")
    def test_requires_secret_and_redacts_it_from_repr(self, _load_env):
        with (
            patch.dict(os.environ, {**ENV, "MAX_WEBHOOK_SECRET": ""}, clear=True),
            self.assertRaisesRegex(ValueError, "MAX_WEBHOOK_SECRET"),
        ):
            Config.from_env()
        with patch.dict(os.environ, ENV, clear=True):
            config = Config.from_env()
        self.assertEqual(config.webhook_url, WEBHOOK_URL)
        self.assertNotIn(SECRET, repr(config))

    @patch("app.config._load_env_file")
    def test_calendar_port_cannot_share_webhook_listener(self, _load_env):
        env = {
            **ENV,
            "CALENDAR_PUBLIC_URL": "https://bot.example.org",
            "CALENDAR_PORT": "8766",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            self.assertRaisesRegex(ValueError, "MAX_WEBHOOK_PORT"),
        ):
            Config.from_env()


class MaxTransportTests(unittest.TestCase):
    @patch("app.max_api.http.client.HTTPSConnection")
    def test_subscribe_uses_official_endpoint_and_checks_body(self, connection_type):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.side_effect = [b'{"success": true}', b'{"success": false}']
        client = MaxAPI("test-token")
        client.register_webhook(WEBHOOK_URL, SECRET)
        request = connection.request.call_args
        self.assertEqual(request.args, ("POST", "/subscriptions"))
        self.assertEqual(
            json.loads(request.kwargs["body"]),
            {
                "url": WEBHOOK_URL,
                "secret": SECRET,
                "update_types": ["bot_started", "message_created", "message_callback"],
            },
        )
        with self.assertRaises(MaxAPIError):
            client.register_webhook(WEBHOOK_URL, SECRET)

    @patch("app.max_api.time.sleep")
    @patch("app.max_api.time.monotonic", side_effect=[10.0, 10.0, 10.0, 10.55])
    @patch("app.max_api.http.client.HTTPSConnection")
    def test_messages_are_spaced_within_same_chat(self, connection_type, _clock, sleep):
        response = connection_type.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"message": {}}'
        client = MaxAPI("test-token")
        client.send(7, "Первое")
        client.send(7, "Второе")
        self.assertGreaterEqual(sleep.call_args.args[0], 0.5)

    @patch("app.max_api.http.client.HTTPSConnection")
    def test_commands_are_sent_as_object_with_a_list(self, connection_type):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"commands": []}'
        MaxAPI("test-token").register_commands({"today": "Расписание на сегодня"})
        request = connection.request.call_args
        self.assertEqual(request.args, ("PATCH", "/me/commands"))
        self.assertEqual(
            json.loads(request.kwargs["body"]),
            {"commands": [{"name": "today", "description": "Расписание на сегодня"}]},
        )

    @patch("app.max_api.http.client.HTTPSConnection")
    def test_nullable_marker_keeps_existing_cursor_and_delivers_updates(
        self, connection_type
    ):
        response = connection_type.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = [
            b'{"marker":null,"updates":[]}',
            b'{"marker":null,"updates":[{"update_type":"bot_started"}]}',
        ]
        api = MaxAPI("test-token")
        self.assertEqual(api.updates(None), (None, []))
        self.assertEqual(api.updates(7), (7, [{"update_type": "bot_started"}]))

    @patch("app.max_api.time.sleep")
    @patch("app.max_api.http.client.HTTPSConnection")
    def test_transient_rejection_retries_only_failed_message_chunk(
        self, connection_type, sleep
    ):
        connection = connection_type.return_value
        response = connection.getresponse.return_value
        response.status = 200
        bad_gateway = Mock(status=503)
        rate_limited = Mock(status=429)
        response.read.return_value = b'{"message": {}}'
        connection.getresponse.side_effect = [
            response,
            bad_gateway,
            rate_limited,
            response,
        ]
        api = MaxAPI("test-token")
        api.send(7, "а" * 3900 + "\n" + "б" * 200)
        bodies = [
            json.loads(call.kwargs["body"])
            for call in connection.request.call_args_list
        ]
        self.assertEqual(
            [item["text"] for item in bodies], ["а" * 3900] + ["б" * 200] * 3
        )
        delays = [call.args[0] for call in sleep.call_args_list]
        self.assertIn(1, delays)
        self.assertIn(2, delays)


class MaxRuntimeTests(unittest.TestCase):
    def test_webhook_runtime_handles_update_and_never_long_polls(self):
        config = Config(
            token="test-token",
            schedule_url="https://example.org",
            replacements_url="https://example.org",
            data_dir=Path("unused"),
            timezone="Europe/Saratov",
            numerator_week_start=dt.date(2026, 10, 12),
            refresh_interval_minutes=60,
            log_level="INFO",
            autopost_enabled=False,
            webhook_url=WEBHOOK_URL,
            webhook_secret=SECRET,
        )
        update = {"update_type": "bot_started", "user": {"user_id": 7}}
        webhook = Mock()
        webhook.receive.side_effect = [("event", update), KeyboardInterrupt]
        with (
            patch("app.max_bot.Webhook", return_value=webhook) as create_webhook,
            patch("app.max_bot.Storage"),
            patch("app.max_bot.ScheduleRepository") as schedules,
            patch("app.max_bot.CalendarService") as calendar,
            patch("app.max_bot.MaxAPI") as api,
            patch("app.max_bot._refresh_schedule"),
            self.assertRaises(KeyboardInterrupt),
        ):
            schedules.return_value.cache = {"semester_key": config.expected_semester}
            run(config)
        self.assertEqual(create_webhook.call_args.args[1:], (8766, SECRET))
        webhook.start.assert_called_once()
        webhook.complete.assert_called_once_with("event")
        webhook.close.assert_called_once()
        calendar.return_value.close.assert_called_once()
        api.return_value.updates.assert_not_called()
        self.assertEqual(api.return_value.send.call_args.args[0], 7)
