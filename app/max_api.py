from __future__ import annotations

import html
import http.client
import json
import re
from typing import Any
from urllib.parse import urlencode

API_HOST = "platform-api2.max.ru"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_MESSAGE_LENGTH = 4000


class MaxAPIError(RuntimeError):
    def __init__(self, status: int):
        super().__init__(f"MAX API returned HTTP {status}")
        self.status = status


class MaxAPI:
    def __init__(self, token: str):
        self._token = token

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
            connection.request(
                method, f"{endpoint}?{urlencode(query)}", body=data, headers=headers
            )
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
        return result

    def updates(self, marker: int | None) -> tuple[int, list[dict[str, Any]]]:
        query = {"timeout": 30, "limit": 50, "types": "bot_started,message_created"}
        if marker is not None:
            query["marker"] = marker
        result = self._request("GET", "/updates", query)
        next_marker = result.get("marker")
        updates = result.get("updates")
        if type(next_marker) is not int or not isinstance(updates, list):
            raise TypeError("Invalid MAX update page")
        return next_marker, [update for update in updates if isinstance(update, dict)]

    def send(
        self,
        user_id: int,
        text: str,
        *,
        buttons: list[list[str]] | None = None,
        formatted: bool = False,
        group: bool = False,
        disable_link_preview: bool = False,
    ) -> None:
        address = "chat_id" if group else "user_id"
        query = {address: user_id}
        if disable_link_preview:
            query["disable_link_preview"] = "true"
        if len(text) > MAX_MESSAGE_LENGTH:
            if formatted:
                text = html.unescape(re.sub(r"</?[bi]>", "", text))
                formatted = False
            while len(text) > MAX_MESSAGE_LENGTH:
                end = text.rfind("\n", 0, MAX_MESSAGE_LENGTH + 1)
                if end <= 0:
                    end = MAX_MESSAGE_LENGTH
                chunk, text = text[:end].rstrip(), text[end:].lstrip("\n")
                if chunk:
                    self._request("POST", "/messages", query, {"text": chunk})

        body: dict[str, Any] = {"text": text}
        if formatted:
            body["format"] = "html"
        if buttons:
            body["attachments"] = [
                {
                    "type": "inline_keyboard",
                    "payload": {
                        "buttons": [
                            [{"type": "message", "text": label} for label in row]
                            for row in buttons
                        ]
                    },
                }
            ]
        if text or buttons:
            self._request("POST", "/messages", query, body)
