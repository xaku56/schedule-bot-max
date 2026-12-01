from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sqlite3
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .max_api import UPDATE_TYPES
from .storage import Storage

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/max/webhook"
_MAX_BODY_BYTES = 256 * 1024
_MAX_PENDING = 512
_MAX_COMPLETED = 10_000


class Webhook:
    """A loopback HTTP receiver and durable inbox for a single bot worker."""

    def __init__(self, storage: Storage, port: int, secret: str):
        if not secret:
            raise ValueError("The MAX webhook secret must be set")
        self.storage = storage
        self.port = port
        self._secret = secret.encode("utf-8")
        self._ready = threading.Event()
        self._server: _WebhookServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._server is not None:
            return
        with self.storage.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS max_webhook_inbox (
                    event_id TEXT PRIMARY KEY,
                    payload TEXT,
                    completed_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS max_webhook_completed
                    ON max_webhook_inbox (completed_at);
                """
            )
            self._prune_completed(db)
        server = _WebhookServer(self)
        self.port = server.server_port
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError:
            server.server_close()
            raise
        self._server = server
        self._thread = thread

    def close(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join()
        self._thread = None
        self._server = None

    def receive(self, timeout: float) -> tuple[str, dict[str, Any]] | None:
        """Return the oldest pending delivery until the worker completes it."""
        deadline = time.monotonic() + timeout
        while True:
            self._ready.clear()
            with self.storage.connect() as db:
                row = db.execute(
                    "SELECT event_id, payload FROM max_webhook_inbox "
                    "WHERE completed_at IS NULL ORDER BY rowid LIMIT 1"
                ).fetchone()
            if row is not None:
                return row["event_id"], json.loads(row["payload"])
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._ready.wait(remaining):
                return None

    def complete(self, event_id: str) -> None:
        with self.storage.connect() as db:
            db.execute(
                "UPDATE max_webhook_inbox SET payload=NULL, completed_at=unixepoch() "
                "WHERE event_id=? AND completed_at IS NULL",
                (event_id,),
            )
            self._prune_completed(db)

    def _prune_completed(self, db: sqlite3.Connection) -> None:
        db.execute(
            "DELETE FROM max_webhook_inbox WHERE completed_at < unixepoch('now', '-7 days')"
        )
        db.execute(
            """
            DELETE FROM max_webhook_inbox WHERE rowid IN (
                SELECT rowid FROM max_webhook_inbox WHERE completed_at IS NOT NULL
                ORDER BY completed_at DESC, rowid DESC LIMIT -1 OFFSET ?
            )
            """,
            (_MAX_COMPLETED,),
        )

    def _accepts_secret(self, value: str) -> bool:
        return hmac.compare_digest(value.encode("utf-8"), self._secret)

    def _enqueue(self, event_id: str, payload: str) -> bool:
        with self.storage.connect() as db:
            cursor = db.execute(
                """
                INSERT INTO max_webhook_inbox (event_id, payload)
                SELECT ?, ? WHERE (
                    SELECT count(*) FROM max_webhook_inbox WHERE completed_at IS NULL
                ) < ?
                ON CONFLICT(event_id) DO NOTHING
                """,
                (event_id, payload, _MAX_PENDING),
            )
            if not cursor.rowcount:
                known = db.execute(
                    "SELECT 1 FROM max_webhook_inbox WHERE event_id=?", (event_id,)
                ).fetchone()
                return known is not None
        self._ready.set()
        return True


class _WebhookServer(ThreadingHTTPServer):
    def __init__(self, webhook: Webhook):
        self.webhook = webhook
        super().__init__(("127.0.0.1", webhook.port), _WebhookHandler)

    def handle_error(self, request, client_address) -> None:
        logger.warning("Could not handle a MAX webhook HTTP request")


class _WebhookHandler(BaseHTTPRequestHandler):
    server: _WebhookServer
    timeout = 5

    def log_message(self, format: str, *args: Any) -> None:
        # BaseHTTPRequestHandler includes the incoming request line in access logs.
        pass

    def _respond(self, status: HTTPStatus) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        if status == HTTPStatus.METHOD_NOT_ALLOWED:
            self.send_header("Allow", "POST")
        self.end_headers()

    def do_GET(self) -> None:
        status = (
            HTTPStatus.METHOD_NOT_ALLOWED
            if self.path == WEBHOOK_PATH
            else HTTPStatus.NOT_FOUND
        )
        self._respond(status)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        if self.path != WEBHOOK_PATH:
            self._respond(HTTPStatus.NOT_FOUND)
            return
        webhook = self.server.webhook
        secrets = self.headers.get_all("X-Max-Bot-Api-Secret", [])
        if len(secrets) != 1 or not webhook._accepts_secret(secrets[0]):
            self._respond(HTTPStatus.FORBIDDEN)
            return
        if self.headers.get_content_type() != "application/json":
            self._respond(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            self._respond(HTTPStatus.LENGTH_REQUIRED)
            return
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        length = lengths[0].strip()
        if not length.isascii() or not length.isdecimal():
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        length = length.lstrip("0")
        if not length:
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        if len(length) > len(str(_MAX_BODY_BYTES)) or int(length) > _MAX_BODY_BYTES:
            self._respond(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        try:
            body = self.rfile.read(int(length))
        except TimeoutError:
            self._respond(HTTPStatus.REQUEST_TIMEOUT)
            return
        if len(body) != int(length):
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        try:
            update = json.loads(body.decode("utf-8"))
            if not isinstance(update, dict) or not isinstance(
                update.get("update_type"), str
            ):
                raise TypeError("Expected a MAX update")
            payload = json.dumps(
                update, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            event_id = _event_id(update, payload)
        except (TypeError, ValueError, RecursionError):
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        try:
            if event_id is not None and not webhook._enqueue(event_id, payload):
                self._respond(HTTPStatus.SERVICE_UNAVAILABLE)
                return
        except sqlite3.Error:
            logger.warning("Could not store a MAX webhook update")
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE)
            return
        self._respond(HTTPStatus.OK)


def _event_id(update: dict[str, Any], payload: str) -> str | None:
    update_type = update["update_type"]
    if update_type not in UPDATE_TYPES:
        return None
    if update_type == "message_callback":
        callback = update.get("callback")
        if not isinstance(callback, dict) or not isinstance(callback.get("user"), dict):
            raise ValueError("Invalid message_callback fields")
        callback_id = callback.get("callback_id")
        if not isinstance(callback_id, str) or not callback_id.strip():
            raise ValueError("Invalid message_callback ID")
        if callback["user"].get("is_bot") or not isinstance(
            callback.get("payload"), str
        ):
            return None
        return "callback:" + hashlib.sha256(callback_id.encode("utf-8")).hexdigest()
    if update_type == "bot_started":
        if not isinstance(update.get("user"), dict):
            raise ValueError("Invalid bot_started user")
    else:
        message = update.get("message")
        if not isinstance(message, dict):
            raise ValueError("Invalid message_created message")
        body = message.get("body")
        if not isinstance(body, dict) or any(
            message.get(field) is not None and not isinstance(message[field], dict)
            for field in ("sender", "recipient")
        ):
            raise ValueError("Invalid message_created fields")
        sender = message.get("sender") or {}
        recipient = message.get("recipient") or {}
        text = body.get("text")
        if sender.get("is_bot") or not isinstance(text, str):
            return None
        if recipient.get("chat_type") == "chat" and not text.lstrip().startswith("/"):
            return None
        mid = body.get("mid")
        if isinstance(mid, str) and mid:
            return "mid:" + hashlib.sha256(mid.encode("utf-8")).hexdigest()
    return "update:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
