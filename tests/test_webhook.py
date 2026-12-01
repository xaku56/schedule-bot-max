import json
import tempfile
import unittest
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from app.storage import Storage
from app.webhook import Webhook


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.storage = Storage(Path(self.directory.name))

    def start_webhook(self):
        webhook = Webhook(self.storage, 0, "test-secret")
        webhook.start()
        self.addCleanup(webhook.close)
        return webhook

    def post(
        self,
        webhook,
        body,
        *,
        secret="test-secret",
        path="/max/webhook",
        method="POST",
        content_length=None,
    ):
        connection = HTTPConnection("127.0.0.1", webhook.port, timeout=3)
        headers = {"Content-Type": "application/json"}
        if content_length is not None:
            headers["Content-Length"] = str(content_length)
        if secret is not None:
            headers["X-Max-Bot-Api-Secret"] = secret
        try:
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                return response.status
        finally:
            connection.close()

    def test_wrong_secret_and_route_do_not_enqueue(self):
        webhook = self.start_webhook()
        payload = b'{"update_type":"bot_started","user":{"user_id":7}}'
        self.assertEqual(self.post(webhook, payload, secret=None), HTTPStatus.FORBIDDEN)
        self.assertEqual(
            self.post(webhook, payload, secret="wrong"), HTTPStatus.FORBIDDEN
        )
        self.assertEqual(
            self.post(webhook, payload, path="/elsewhere"), HTTPStatus.NOT_FOUND
        )
        self.assertEqual(
            self.post(webhook, payload, method="GET"), HTTPStatus.METHOD_NOT_ALLOWED
        )
        self.assertIsNone(webhook.receive(timeout=0))

    def test_invalid_and_oversized_requests_do_not_enqueue(self):
        webhook = self.start_webhook()
        for payload in (
            b"{oops",
            b"[]",
            b'{"update_type":[]}',
            b'{"update_type":"message_created","message":[]}',
            b'{"update_type":"message_created","message":{"body":[]}}',
            b'{"update_type":"bot_started","user":"oops"}',
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.post(webhook, payload), HTTPStatus.BAD_REQUEST)
        self.assertEqual(
            self.post(webhook, b"", content_length=256 * 1024 + 1),
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        )
        self.assertIsNone(webhook.receive(timeout=0))

    def test_unsupported_event_is_acknowledged_without_enqueueing(self):
        webhook = self.start_webhook()
        payload = b'{"update_type":"message_edited","timestamp":123}'
        self.assertEqual(self.post(webhook, payload), HTTPStatus.OK)
        self.assertIsNone(webhook.receive(timeout=0))

    def test_callback_is_queued_and_deduplicated_by_button_press(self):
        webhook = self.start_webhook()
        event = {
            "update_type": "message_callback",
            "callback": {
                "callback_id": "press.1",
                "payload": "/group",
                "user": {"user_id": 7, "is_bot": False},
            },
            "message": {
                "body": {"mid": "menu.1"},
                "recipient": {"chat_type": "chat", "chat_id": -90},
            },
        }
        for timestamp in (1, 2):
            payload = json.dumps({**event, "timestamp": timestamp})
            self.assertEqual(self.post(webhook, payload), HTTPStatus.OK)
        first_id, first = webhook.receive(timeout=0)
        self.assertEqual(first["callback"]["payload"], "/group")
        webhook.complete(first_id)
        self.assertIsNone(webhook.receive(timeout=0))

        event["callback"]["callback_id"] = "press.2"
        self.assertEqual(self.post(webhook, json.dumps(event)), HTTPStatus.OK)
        second_id, _ = webhook.receive(timeout=0)
        self.assertNotEqual(first_id, second_id)

    def test_acknowledged_event_survives_restart_and_retries_deduplicate_by_mid(self):
        webhook = self.start_webhook()
        event = {
            "update_type": "message_created",
            "timestamp": 123,
            "message": {
                "body": {"mid": "mid.1", "text": "Сегодня"},
                "recipient": {"chat_type": "dialog", "user_id": 7},
                "sender": {"user_id": 7, "is_bot": False},
            },
        }
        payload = json.dumps(event)
        self.assertEqual(self.post(webhook, payload), HTTPStatus.OK)
        webhook.close()

        webhook = self.start_webhook()
        event_id, update = webhook.receive(timeout=0)
        self.assertEqual(update, event)
        self.assertEqual(
            self.post(webhook, json.dumps({**event, "timestamp": 456})), HTTPStatus.OK
        )
        webhook.complete(event_id)
        webhook.close()

        webhook = self.start_webhook()
        self.assertEqual(self.post(webhook, payload), HTTPStatus.OK)
        self.assertIsNone(webhook.receive(timeout=0))

    def test_retries_without_mid_deduplicate_regardless_of_json_key_order(self):
        webhook = self.start_webhook()
        event = {"update_type": "bot_started", "timestamp": 123, "user": {"user_id": 7}}
        self.assertEqual(self.post(webhook, json.dumps(event)), HTTPStatus.OK)
        event_id, update = webhook.receive(timeout=0)
        self.assertEqual(update, event)
        webhook.complete(event_id)

        reversed_event = dict(reversed(list(event.items())))
        self.assertEqual(self.post(webhook, json.dumps(reversed_event)), HTTPStatus.OK)
        self.assertIsNone(webhook.receive(timeout=0))
        self.assertEqual(
            self.post(webhook, json.dumps({**event, "timestamp": 456})), HTTPStatus.OK
        )
        self.assertEqual(webhook.receive(timeout=0)[1]["timestamp"], 456)

    @patch("app.webhook._MAX_PENDING", 1)
    def test_full_inbox_accepts_known_deliveries_and_retries_new_ones(self):
        webhook = self.start_webhook()
        first = b'{"update_type":"bot_started","user":{"user_id":7}}'
        second = b'{"update_type":"bot_started","user":{"user_id":8}}'
        self.assertEqual(self.post(webhook, first), HTTPStatus.OK)
        self.assertEqual(self.post(webhook, second), HTTPStatus.SERVICE_UNAVAILABLE)
        self.assertEqual(self.post(webhook, first), HTTPStatus.OK)
        event_id, update = webhook.receive(timeout=0)
        self.assertEqual(update["user"]["user_id"], 7)
        webhook.complete(event_id)
        self.assertIsNone(webhook.receive(timeout=0))
        self.assertEqual(self.post(webhook, second), HTTPStatus.OK)
        self.assertEqual(webhook.receive(timeout=0)[1]["user"]["user_id"], 8)

    def test_group_conversation_is_not_persisted_as_a_command(self):
        webhook = self.start_webhook()
        message = {
            "recipient": {"chat_type": "chat", "chat_id": -90},
            "sender": {"user_id": 7, "is_bot": False},
            "body": {"mid": "mid.2", "text": "Завтра"},
        }
        event = {"update_type": "message_created", "message": message}
        self.assertEqual(self.post(webhook, json.dumps(event)), HTTPStatus.OK)
        self.assertIsNone(webhook.receive(timeout=0))
        message["body"]["text"] = "/tomorrow"
        self.assertEqual(self.post(webhook, json.dumps(event)), HTTPStatus.OK)
        self.assertEqual(webhook.receive(timeout=0)[1], event)
