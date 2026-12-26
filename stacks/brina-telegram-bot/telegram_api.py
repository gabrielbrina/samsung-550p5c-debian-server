"""Minimal Telegram Bot API client & fail-closed authorization (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
import ssl
from typing import Any

TELEGRAM_HOST = "api.telegram.org"
MAX_RESPONSE_BYTES = 1_048_576
MAX_MESSAGE_LENGTH = 4000

_FORBIDDEN_MESSAGE_KEYS = frozenset(
    {
        "forward_origin",
        "forward_from",
        "forward_from_chat",
        "forward_date",
        "edit_date",
        "photo",
        "document",
        "audio",
        "voice",
        "video",
        "video_note",
        "sticker",
        "animation",
        "contact",
        "location",
        "venue",
        "poll",
        "dice",
        "media_group_id",
        "via_bot",
    }
)


class TelegramAPIError(RuntimeError):
    """Raised when the Telegram Bot API returns an error or invalid response."""


@dataclass(frozen=True)
class AuthorizedMessage:
    update_id: int
    chat_id: int
    from_id: int
    text: str


def authorize_update(update: Any, allowed_chat_id: int) -> AuthorizedMessage | None:
    """Strictly validate a Telegram update. Returns None on any unauthorized/disallowed update."""
    if not isinstance(update, dict):
        return None
    update_id = update.get("update_id")
    if type(update_id) is not int:
        return None

    # Only plain private messages are permitted (reject edits, callbacks, channels, etc.).
    message = update.get("message")
    if not isinstance(message, dict):
        return None

    if any(k in message for k in _FORBIDDEN_MESSAGE_KEYS):
        return None

    chat = message.get("chat")
    sender = message.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return None

    if chat.get("type") != "private":
        return None
    chat_id = chat.get("id")
    from_id = sender.get("id")
    if type(chat_id) is not int or type(from_id) is not int:
        return None
    if sender.get("is_bot") is not False:
        return None
    if chat_id != allowed_chat_id or from_id != allowed_chat_id:
        return None

    text = message.get("text")
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None

    return AuthorizedMessage(
        update_id=update_id,
        chat_id=chat_id,
        from_id=from_id,
        text=stripped,
    )


def split_telegram_text(text: str, limit: int = MAX_MESSAGE_LENGTH) -> list[str]:
    """Split long replies safely below Telegram's 4096-character limit."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip("\n")
    return chunks


class TelegramClient:
    """HTTPS-only Telegram Bot API client using http.client."""

    def __init__(self, token: str, *, timeout: int = 15) -> None:
        if not token or any(ch in token for ch in ("\r", "\n", " ")):
            raise ValueError("Invalid Telegram bot token format")
        self._token = token
        self._timeout = timeout
        self._ssl_ctx = ssl.create_default_context()

    def _call(self, method: str, payload: dict[str, Any] | None = None, *, timeout: int | None = None) -> Any:
        body = json.dumps(payload or {}).encode("utf-8")
        path = f"/bot{self._token}/{method}"
        conn = http.client.HTTPSConnection(
            TELEGRAM_HOST,
            443,
            timeout=timeout or self._timeout,
            context=self._ssl_ctx,
        )
        try:
            conn.request(
                "POST",
                path,
                body=body,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise TelegramAPIError(f"Telegram response too large for {method}")
        except (OSError, http.client.HTTPException) as exc:
            # Never include the token/path in error messages.
            raise TelegramAPIError(f"Telegram transport error on {method}: {type(exc).__name__}") from None
        finally:
            conn.close()

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TelegramAPIError(f"Invalid JSON from Telegram on {method}") from exc

        if not isinstance(data, dict) or data.get("ok") is not True:
            code = data.get("error_code") if isinstance(data, dict) else resp.status
            desc = data.get("description", "unknown error") if isinstance(data, dict) else "non-object response"
            raise TelegramAPIError(f"Telegram API error on {method} (code={code}): {desc}")

        return data.get("result")

    def get_webhook_info(self) -> dict[str, Any]:
        result = self._call("getWebhookInfo")
        if not isinstance(result, dict):
            raise TelegramAPIError("getWebhookInfo returned non-object result")
        return result

    def assert_no_webhook(self) -> None:
        """Fail closed if a webhook is configured on the bot."""
        info = self.get_webhook_info()
        url = info.get("url", "")
        if isinstance(url, str) and url.strip():
            raise TelegramAPIError("Refusing to poll: an active Telegram webhook is configured")

    def get_updates(self, *, offset: int = 0, timeout: int = 25, limit: int = 20) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": int(timeout),
            "limit": int(limit),
            "allowed_updates": ["message"],
        }
        if offset > 0:
            payload["offset"] = int(offset)
        result = self._call("getUpdates", payload, timeout=timeout + 10)
        if not isinstance(result, list):
            raise TelegramAPIError("getUpdates returned non-list result")
        return result

    def send_message(self, chat_id: int, text: str) -> None:
        for chunk in split_telegram_text(text):
            self._call(
                "sendMessage",
                {
                    "chat_id": int(chat_id),
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
            )
