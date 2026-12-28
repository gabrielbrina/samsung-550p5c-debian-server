"""Minimal Telegram Bot API client & fail-closed authorization (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
from pathlib import Path
import secrets
import ssl
from typing import Any

TELEGRAM_HOST = "api.telegram.org"
MAX_RESPONSE_BYTES = 1_048_576
MAX_MESSAGE_LENGTH = 4000
MAX_VIDEO_UPLOAD_BYTES = 45 * 1024 * 1024
MAX_DOCUMENT_UPLOAD_BYTES = 49 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 65536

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


@dataclass(frozen=True)
class AuthorizedCallback:
    update_id: int
    callback_query_id: str
    chat_id: int
    from_id: int
    message_id: int
    data: str


@dataclass(frozen=True)
class AuthorizedMediaCommand:
    update_id: int
    chat_id: int
    from_id: int
    kind: str  # "photo" or "voice"
    file_id: str
    caption: str


def authorize_callback_query(update: Any, allowed_chat_id: int) -> AuthorizedCallback | None:
    """Strictly validate a Telegram callback_query update (fail-closed)."""
    if not isinstance(update, dict):
        return None
    update_id = update.get("update_id")
    if type(update_id) is not int:
        return None

    cb = update.get("callback_query")
    if not isinstance(cb, dict):
        return None
    cb_id = cb.get("id")
    data = cb.get("data")
    if not isinstance(cb_id, str) or not cb_id.strip():
        return None
    if not isinstance(data, str) or not data.strip() or len(data) > 64:
        return None

    sender = cb.get("from")
    message = cb.get("message")
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return None
    chat = message.get("chat")
    message_id = message.get("message_id")
    if not isinstance(chat, dict) or type(message_id) is not int:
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

    return AuthorizedCallback(
        update_id=update_id,
        callback_query_id=cb_id,
        chat_id=chat_id,
        from_id=from_id,
        message_id=message_id,
        data=data.strip(),
    )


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


_MEDIA_ALWAYS_FORBIDDEN = frozenset(
    {
        "forward_origin",
        "forward_from",
        "forward_from_chat",
        "forward_date",
        "edit_date",
        "media_group_id",
        "via_bot",
    }
)


def authorize_media_command(update: Any, allowed_chat_id: int) -> AuthorizedMediaCommand | None:
    """Strictly authorize a photo (/oraculo) or voice (/correio) command from allowed_chat_id."""
    if not isinstance(update, dict):
        return None
    update_id = update.get("update_id")
    if type(update_id) is not int:
        return None
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    if any(k in message for k in _MEDIA_ALWAYS_FORBIDDEN):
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

    caption = message.get("caption")
    if not isinstance(caption, str):
        return None
    stripped = caption.strip()
    if not stripped.startswith("/"):
        return None
    first_tok = stripped.split(maxsplit=1)[0].split("@", 1)[0].lower()

    if first_tok == "/oraculo" and isinstance(message.get("photo"), list) and message["photo"]:
        best = message["photo"][-1]
        file_id = best.get("file_id") if isinstance(best, dict) else None
        if isinstance(file_id, str) and file_id.strip():
            return AuthorizedMediaCommand(
                update_id=update_id,
                chat_id=chat_id,
                from_id=from_id,
                kind="photo",
                file_id=file_id.strip(),
                caption=stripped,
            )
    if first_tok == "/correio" and isinstance(message.get("voice"), dict):
        file_id = message["voice"].get("file_id")
        if isinstance(file_id, str) and file_id.strip():
            return AuthorizedMediaCommand(
                update_id=update_id,
                chat_id=chat_id,
                from_id=from_id,
                kind="voice",
                file_id=file_id.strip(),
                caption=stripped,
            )
    return None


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
            "allowed_updates": ["message", "callback_query"],
        }
        if offset > 0:
            payload["offset"] = int(offset)
        result = self._call("getUpdates", payload, timeout=timeout + 10)
        if not isinstance(result, list):
            raise TelegramAPIError("getUpdates returned non-list result")
        return result

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> int | None:
        chunks = split_telegram_text(text)
        last_message_id: int | None = None
        for idx, chunk in enumerate(chunks):
            payload: dict[str, Any] = {
                "chat_id": int(chat_id),
                "text": chunk,
                "disable_web_page_preview": True,
            }
            if reply_markup is not None and idx == len(chunks) - 1:
                payload["reply_markup"] = reply_markup
            res = self._call("sendMessage", payload)
            if isinstance(res, dict) and type(res.get("message_id")) is int:
                last_message_id = res["message_id"]
        return last_message_id

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
            "text": text[:MAX_MESSAGE_LENGTH],
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        self._call("editMessageText", payload)

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text[:200]
        self._call("answerCallbackQuery", payload)

    def set_my_commands(
        self,
        commands: list[dict[str, str]],
        *,
        scope: dict[str, Any] | None = None,
    ) -> bool:
        """Register the bot's native Telegram '/' command menu."""
        payload: dict[str, Any] = {"commands": commands}
        if scope is not None:
            payload["scope"] = scope
        result = self._call("setMyCommands", payload)
        return bool(result)

    def remove_keyboard(
        self,
        chat_id: int,
        text: str = "Teclado antigo removido.",
    ) -> int | None:
        """Send a message with ReplyKeyboardRemove to clear any stale ReplyKeyboardMarkup."""
        return self.send_message(
            chat_id,
            text,
            reply_markup={"remove_keyboard": True},
        )

    def send_photo_id(
        self,
        chat_id: int,
        file_id: str,
        caption: str = "",
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> int | None:
        """Send a photo referenced by Telegram file_id."""
        payload: dict[str, Any] = {
            "chat_id": int(chat_id),
            "photo": file_id,
        }
        if caption:
            payload["caption"] = caption[:1000]
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = self._call("sendPhoto", payload)
        if isinstance(res, dict) and type(res.get("message_id")) is int:
            return res["message_id"]
        return None

    def _send_multipart_file(
        self,
        method: str,
        file_field: str,
        file_path: Path,
        content_type: str,
        fields: dict[str, str],
        *,
        max_bytes: int,
        timeout: int = 120,
    ) -> None:
        """Stream a local file as multipart/form-data in 64 KiB chunks (constant RAM)."""
        size = file_path.stat().st_size
        if size <= 0 or size > max_bytes:
            raise TelegramAPIError(f"File size {size} out of upload bounds for {method}")

        safe_name = file_path.name.replace('"', "_").replace("\r", "").replace("\n", "")
        boundary = f"----BrinaBot{secrets.token_hex(12)}"

        head_parts: list[bytes] = []
        for name, value in fields.items():
            head_parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode("utf-8")
            )
        head_parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        prefix = b"".join(head_parts)
        suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")
        content_length = len(prefix) + size + len(suffix)

        path = f"/bot{self._token}/{method}"
        conn = http.client.HTTPSConnection(
            TELEGRAM_HOST,
            443,
            timeout=timeout,
            context=self._ssl_ctx,
        )
        try:
            conn.putrequest("POST", path)
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(content_length))
            conn.putheader("Accept", "application/json")
            conn.endheaders()

            conn.send(prefix)
            with file_path.open("rb") as fh:
                while True:
                    chunk = fh.read(UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    conn.send(chunk)
            conn.send(suffix)

            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise TelegramAPIError(f"Telegram response too large for {method}")
        except (OSError, http.client.HTTPException) as exc:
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

    def send_video(self, chat_id: int, video_path: Path, caption: str = "", *, timeout: int = 120) -> None:
        """Stream a local MP4 file (<= 45 MiB) via Telegram sendVideo."""
        fields = {"chat_id": str(int(chat_id)), "supports_streaming": "true"}
        if caption:
            fields["caption"] = caption[:1000]
        self._send_multipart_file(
            "sendVideo",
            "video",
            video_path,
            "video/mp4",
            fields,
            max_bytes=MAX_VIDEO_UPLOAD_BYTES,
            timeout=timeout,
        )

    def send_document(self, chat_id: int, doc_path: Path, caption: str = "", *, timeout: int = 120) -> None:
        """Stream a local file (<= 49 MiB) via Telegram sendDocument."""
        ext = doc_path.suffix.lower()
        ctype = "application/pdf" if ext == ".pdf" else (
            "application/epub+zip" if ext == ".epub" else "application/octet-stream"
        )
        fields = {"chat_id": str(int(chat_id))}
        if caption:
            fields["caption"] = caption[:1000]
        self._send_multipart_file(
            "sendDocument",
            "document",
            doc_path,
            ctype,
            fields,
            max_bytes=MAX_DOCUMENT_UPLOAD_BYTES,
            timeout=timeout,
        )
