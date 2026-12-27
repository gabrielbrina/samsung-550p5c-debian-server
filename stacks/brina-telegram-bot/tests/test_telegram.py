"""Unit tests for telegram_api.py (fail-closed authorization & webhook refusal)."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from telegram_api import (
    TelegramAPIError,
    TelegramClient,
    authorize_callback_query,
    authorize_update,
    split_telegram_text,
)

ALLOWED_ID = 123456789


def _valid_update(text: str = "/status", update_id: int = 1) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "chat": {"id": ALLOWED_ID, "type": "private"},
            "from": {"id": ALLOWED_ID, "is_bot": False},
            "text": text,
        },
    }


class TestTelegramAuth(unittest.TestCase):
    def test_allows_valid_private_message(self) -> None:
        msg = authorize_update(_valid_update(" /status "), ALLOWED_ID)
        self.assertIsNotNone(msg)
        assert msg is not None
        self.assertEqual(msg.text, "/status")
        self.assertEqual(msg.chat_id, ALLOWED_ID)
        self.assertEqual(msg.from_id, ALLOWED_ID)

    def test_rejects_wrong_chat_or_from_or_bot(self) -> None:
        u1 = _valid_update()
        u1["message"]["chat"]["id"] = 999
        self.assertIsNone(authorize_update(u1, ALLOWED_ID))

        u2 = _valid_update()
        u2["message"]["from"]["id"] = 999
        self.assertIsNone(authorize_update(u2, ALLOWED_ID))

        u3 = _valid_update()
        u3["message"]["from"]["is_bot"] = True
        self.assertIsNone(authorize_update(u3, ALLOWED_ID))

    def test_rejects_group_edit_callback_forward_and_attachments(self) -> None:
        group = _valid_update()
        group["message"]["chat"]["type"] = "group"
        self.assertIsNone(authorize_update(group, ALLOWED_ID))

        edited = {"update_id": 2, "edited_message": _valid_update()["message"]}
        self.assertIsNone(authorize_update(edited, ALLOWED_ID))

        callback = {"update_id": 3, "callback_query": {"id": "1", "from": {"id": ALLOWED_ID}}}
        self.assertIsNone(authorize_update(callback, ALLOWED_ID))

        for forbidden_key in ("forward_origin", "forward_from", "edit_date", "photo", "document", "voice"):
            upd = _valid_update()
            upd["message"][forbidden_key] = {"x": 1}
            self.assertIsNone(authorize_update(upd, ALLOWED_ID), msg=f"should reject {forbidden_key}")

    def test_refuses_polling_when_webhook_exists(self) -> None:
        client = TelegramClient("dummy-token")
        with patch.object(client, "get_webhook_info", return_value={"url": "https://example.com/hook"}):
            with self.assertRaises(TelegramAPIError):
                client.assert_no_webhook()

        with patch.object(client, "get_webhook_info", return_value={"url": ""}):
            client.assert_no_webhook()

    def test_split_telegram_text(self) -> None:
        text = "linha\n" * 100
        chunks = split_telegram_text(text, limit=120)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 120)

    def test_authorize_callback_query_fail_closed(self) -> None:
        valid = {
            "update_id": 10,
            "callback_query": {
                "id": "cb-123",
                "data": "panel:saude",
                "from": {"id": ALLOWED_ID, "is_bot": False},
                "message": {"message_id": 42, "chat": {"id": ALLOWED_ID, "type": "private"}},
            },
        }
        cb = authorize_callback_query(valid, ALLOWED_ID)
        self.assertIsNotNone(cb)
        assert cb is not None
        self.assertEqual(cb.data, "panel:saude")
        self.assertEqual(cb.message_id, 42)

        bad_from = json.loads(json.dumps(valid))
        bad_from["callback_query"]["from"]["id"] = 999
        self.assertIsNone(authorize_callback_query(bad_from, ALLOWED_ID))

        bad_bot = json.loads(json.dumps(valid))
        bad_bot["callback_query"]["from"]["is_bot"] = True
        self.assertIsNone(authorize_callback_query(bad_bot, ALLOWED_ID))

        bad_chat = json.loads(json.dumps(valid))
        bad_chat["callback_query"]["message"]["chat"]["type"] = "group"
        self.assertIsNone(authorize_callback_query(bad_chat, ALLOWED_ID))

        bad_data = json.loads(json.dumps(valid))
        bad_data["callback_query"]["data"] = "x" * 65
        self.assertIsNone(authorize_callback_query(bad_data, ALLOWED_ID))

    def test_streaming_multipart_upload(self) -> None:
        payload = b"0123456789abcdef" * 10000  # 160 KB (> 2 chunks of 64 KiB)
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "BRINA-Sunday-2026-12-27.pdf"
            doc.write_bytes(payload)

            sent_chunks: list[bytes] = []
            headers: dict[str, str] = {}
            fake_resp = MagicMock()
            fake_resp.read.return_value = b'{"ok":true,"result":{"message_id":7}}'
            fake_resp.status = 200

            fake_conn = MagicMock()
            fake_conn.putheader.side_effect = lambda k, v: headers.__setitem__(k, v)
            fake_conn.send.side_effect = lambda b: sent_chunks.append(bytes(b))
            fake_conn.getresponse.return_value = fake_resp

            client = TelegramClient("dummy-token")
            with patch("telegram_api.http.client.HTTPSConnection", return_value=fake_conn):
                client.send_document(ALLOWED_ID, doc, caption="Sunday")

            body = b"".join(sent_chunks)
            self.assertEqual(int(headers["Content-Length"]), len(body))
            self.assertIn(payload, body)
            self.assertGreaterEqual(len(sent_chunks), 5)  # prefix + 3 data chunks + suffix

    def test_set_my_commands_calls_api(self) -> None:
        client = TelegramClient("dummy-token")
        cmds = [{"command": "painel", "description": "Painel interativo"}]
        with patch.object(client, "_call", return_value=True) as mock_call:
            self.assertTrue(client.set_my_commands(cmds))
            mock_call.assert_called_once_with("setMyCommands", {"commands": cmds})

        with patch.object(client, "_call", return_value=True) as mock_call:
            scope = {"type": "all_private_chats"}
            self.assertTrue(client.set_my_commands(cmds, scope=scope))
            mock_call.assert_called_once_with("setMyCommands", {"commands": cmds, "scope": scope})

        with patch.object(client, "_call", return_value=False):
            self.assertFalse(client.set_my_commands(cmds))

    def test_remove_keyboard_sends_reply_keyboard_remove(self) -> None:
        client = TelegramClient("dummy-token")
        with patch.object(client, "_call", return_value={"message_id": 77}) as mock_call:
            mid = client.remove_keyboard(ALLOWED_ID, "Limpo!")
            self.assertEqual(mid, 77)
            mock_call.assert_called_once_with(
                "sendMessage",
                {
                    "chat_id": ALLOWED_ID,
                    "text": "Limpo!",
                    "disable_web_page_preview": True,
                    "reply_markup": {"remove_keyboard": True},
                },
            )


if __name__ == "__main__":
    unittest.main()
