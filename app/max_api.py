from __future__ import annotations

import html
import http.client
import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

API_HOST = "platform-api2.max.ru"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_MESSAGE_LENGTH = 4000
UPDATE_TYPES = ("bot_started", "message_created", "message_callback")


@dataclass(frozen=True)
class CallbackButton:
    text: str
    payload: str


def message_pages(text: str, formatted: bool) -> tuple[list[str], bool]:
    if len(text) <= MAX_MESSAGE_LENGTH:
        return [text], formatted
    if formatted:
        text = html.unescape(re.sub(r"</?[bi]>", "", text))
    pages = []
    while len(text) > MAX_MESSAGE_LENGTH:
        end = text.rfind("\n", 0, MAX_MESSAGE_LENGTH + 1)
        if end <= 0:
            end = MAX_MESSAGE_LENGTH
        chunk, text = text[:end].rstrip(), text[end:].lstrip("\n")
        if chunk:
            pages.append(chunk)
    if text or not pages:
        pages.append(text)
    return pages, False


class MaxAPIError(RuntimeError):
    def __init__(self, status: int):
        message = (
            "MAX API rejected the request"
            if status == 200
            else f"MAX API returned HTTP {status}"
        )
        super().__init__(message)
        self.status = status


class MaxAPI:
    def __init__(self, token: str):
        self._token = token
        self._next_send = 0.0
        self._next_by_peer: dict[tuple[str, int], float] = {}

    def _request(
        self, method: str, endpoint: str, query: dict, body: dict | None = None
    ) -> dict[str, Any]:
        connection = http.client.HTTPSConnection(API_HOST, timeout=40)
        headers = {"Authorization": self._token, "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            url = f"{endpoint}?{urlencode(query)}" if query else endpoint
            connection.request(method, url, body=data, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                raise MaxAPIError(response.status)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        finally:
            connection.close()
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("MAX API response is too large")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise TypeError("Unexpected MAX API response")
        if result.get("success") is False:
            raise MaxAPIError(200)
        return result

    def updates(self, marker: int | None) -> tuple[int | None, list[dict[str, Any]]]:
        query = {"timeout": 30, "limit": 50, "types": ",".join(UPDATE_TYPES)}
        if marker is not None:
            query["marker"] = marker
        result = self._request("GET", "/updates", query)
        next_marker = result.get("marker")
        if next_marker is None:
            next_marker = marker
        updates = result.get("updates")
        if (next_marker is not None and type(next_marker) is not int) or not isinstance(
            updates, list
        ):
            raise TypeError("Invalid MAX update page")
        return next_marker, [update for update in updates if isinstance(update, dict)]

    def register_webhook(self, url: str, secret: str) -> None:
        result = self._request(
            "POST",
            "/subscriptions",
            {},
            {"url": url, "secret": secret, "update_types": UPDATE_TYPES},
        )
        if result.get("success") is not True:
            raise MaxAPIError(200)

    def register_commands(self, commands: dict[str, str]) -> None:
        self._request(
            "PATCH",
            "/me/commands",
            {},
            {
                "commands": [
                    {"name": name, "description": description}
                    for name, description in commands.items()
                ]
            },
        )

    def answer_callback(
        self,
        callback_id: str,
        *,
        text: str | None = None,
        buttons: list[list[CallbackButton | str]] | None = None,
        formatted: bool = False,
        disable_link_preview: bool = False,
    ) -> None:
        query = {"callback_id": callback_id}
        if disable_link_preview:
            query["disable_link_preview"] = "true"
        body = {}
        if text is not None:
            message = self._message_body(text, buttons, formatted)
            message.setdefault("attachments", [])
            body["message"] = message
        self._request("POST", "/answers", query, body)

    def _send_chunk(self, peer: tuple[str, int], query: dict, body: dict) -> None:
        for attempt in range(4):
            now = time.monotonic()
            self._next_by_peer = {
                key: deadline
                for key, deadline in self._next_by_peer.items()
                if deadline > now
            }
            delay = max(self._next_send, self._next_by_peer.get(peer, 0.0)) - now
            if delay > 0:
                time.sleep(delay)
            now = time.monotonic()
            self._next_send = now + 0.04
            self._next_by_peer[peer] = now + 0.51
            try:
                self._request("POST", "/messages", query, body)
            except MaxAPIError as error:
                if attempt == 3 or not (
                    error.status == 429 or 500 <= error.status <= 599
                ):
                    raise
                time.sleep(2**attempt)
            else:
                return

    def send(
        self,
        user_id: int,
        text: str,
        *,
        buttons: list[list[CallbackButton | str]] | None = None,
        formatted: bool = False,
        group: bool = False,
        disable_link_preview: bool = False,
    ) -> None:
        address = "chat_id" if group else "user_id"
        peer = (address, user_id)
        query = {address: user_id}
        if disable_link_preview:
            query["disable_link_preview"] = "true"
        pages, formatted = message_pages(text, formatted)
        for page in pages[:-1]:
            self._send_chunk(peer, query, {"text": page})
        text = pages[-1]
        if text or buttons:
            self._send_chunk(peer, query, self._message_body(text, buttons, formatted))

    @staticmethod
    def _message_body(
        text: str, buttons: list[list[CallbackButton | str]] | None, formatted: bool
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"text": text}
        if formatted:
            body["format"] = "html"
        if buttons:
            body["attachments"] = [
                {
                    "type": "inline_keyboard",
                    "payload": {
                        "buttons": [
                            [
                                {
                                    "type": "callback",
                                    "text": button.text,
                                    "payload": button.payload,
                                }
                                if isinstance(button, CallbackButton)
                                else {"type": "message", "text": button}
                                for button in row
                            ]
                            for row in buttons
                        ]
                    },
                }
            ]
        return body
