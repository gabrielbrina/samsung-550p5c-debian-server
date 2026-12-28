"""Offline tests for the queue, forced command and login trigger."""

import configparser
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Iterator
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import deliver
from city_mail import CityMailMessage, CityMailStore


class QueueCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "private" / "mail.db"
        self.store = CityMailStore(self.path)
        self.addCleanup(self.store.close)


class StoreTests(QueueCase):
    def test_concurrent_first_open(self) -> None:
        path = self.path.parent / "new.db"
        start = threading.Barrier(4, timeout=5)

        def seal(number: int) -> int:
            start.wait()
            with CityMailStore(path) as store:
                return store.seal_text("surface", str(number)).id

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sorted(pool.map(seal, range(4))), [1, 2, 3, 4])

    def test_seal_and_reopen(self) -> None:
        voice = self.store.seal_voice(" Surface ", "abc", "Olá", "samsung", 0)
        text = self.store.seal_text("THINKPAD", "Lembrete", created_at=1)
        self.assertEqual(voice, CityMailMessage(1, "surface", "voice", "abc", "Olá", "samsung", 0, None))
        self.assertEqual(text, CityMailMessage(2, "thinkpad", "text", None, "Lembrete", "", 1, None))
        self.store.close()
        with CityMailStore(self.path) as reopened:
            self.assertEqual(reopened.list_pending(), [voice, text])
        with self.assertRaises(sqlite3.ProgrammingError):
            reopened.list_pending()

    def test_invalid_inputs_never_enter_queue(self) -> None:
        for target in ("", "phone", "surface;exit", "think pad"):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    self.store.seal_text(target, "x")
                with self.assertRaises(ValueError):
                    self.store.list_pending(target)
                with self.assertRaises(ValueError):
                    self.store.list_recent(target=target)
        for kind, fields in [
            ("video", {"text": "x"}), ("voice", {}), ("voice", {"file_id": " \t"}),
            ("voice", {"file_id": "x" * 257}), ("voice", {"file_id": "x", "text": "x" * 1025}),
            ("text", {"file_id": "x", "text": "x"}), ("text", {}), ("text", {"text": "\n \t"}),
            ("text", {"text": "x" * 1025}), ("text", {"text": "x", "sender_host": "x" * 65}),
            ("text", {"text": "x", "created_at": float("nan")}),
        ]:
            with self.subTest(kind=kind, fields=fields), self.assertRaises(ValueError):
                self.store.seal("surface", kind, **fields)
        self.assertEqual(self.store.list_pending(), [])
        self.store.seal_voice("surface", "f" * 256, "á" * 1024, "h" * 64)
        self.store.seal_text("thinkpad", "á" * 1024)

    def test_order_filter_counts_recent_and_idempotence(self) -> None:
        self.assertEqual(self.store.pending_counts(), {"surface": 0, "thinkpad": 0})
        later = self.store.seal_text("surface", "B", created_at=20)
        first = self.store.seal_voice("thinkpad", "id", created_at=10)
        tied = self.store.seal_text("surface", "A", created_at=10)
        self.assertEqual(self.store.list_pending(), [first, tied, later])
        self.assertEqual(self.store.list_pending(" SURFACE "), [tied, later])
        self.assertEqual(self.store.pending_counts(), {"surface": 2, "thinkpad": 1})
        self.assertTrue(self.store.mark_delivered(first.id, 30))
        self.assertFalse(self.store.mark_delivered(first.id, 31))
        self.assertFalse(self.store.mark_delivered(999))
        self.assertEqual(self.store.list_pending(), [tied, later])
        self.assertEqual(self.store.pending_counts(), {"surface": 2, "thinkpad": 0})
        self.assertEqual(self.store.list_recent(2), [later, tied])
        self.assertEqual(self.store.list_recent(0), [])
        self.assertEqual(self.store.list_recent(target="thinkpad")[0].delivered_at, 30)
        self.assertEqual([m.id for m in self.store.list_recent()], [later.id, tied.id, first.id])
        with self.assertRaises(ValueError):
            self.store.list_recent(-1)

    def test_private_wal_schema_and_constraints(self) -> None:
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        db = self.store._db
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertGreater(db.execute("PRAGMA busy_timeout").fetchone()[0], 0)
        columns = db.execute("PRAGMA table_info(city_mail_messages)")
        self.assertEqual([row["name"] for row in columns], [
            "id", "target", "kind", "file_id", "text", "sender_host", "created_at", "delivered_at",
        ])
        index = db.execute("PRAGMA index_info(city_mail_pending)")
        self.assertEqual([row["name"] for row in index], ["target", "delivered_at", "created_at", "id"])
        for values in [("phone", "text", None, "x"), ("surface", "photo", None, "x"),
                       ("surface", "text", "id", "x"), ("thinkpad", "voice", None, "")]:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO city_mail_messages (target,kind,file_id,text,created_at) "
                           "VALUES (?,?,?,?,0)", values)


class DeliveryTests(QueueCase):
    def setUp(self) -> None:
        super().setUp()
        self.token = "offline-token-do-not-print"
        self.enterContext(patch.dict(os.environ, {
            "CITY_MAIL_DB_PATH": str(self.path),
            "ALLOWED_TELEGRAM_CHAT_ID": "42",
            "TELEGRAM_BOT_TOKEN": self.token,
        }, clear=True))
        self.http = self.enterContext(patch("urllib.request.urlopen"))
        self.http.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'

    def invoke(self, *args: str, sender: deliver.Sender | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = deliver.main(args, sender=sender)
        self.assertNotIn(self.token, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def test_only_pending_for_this_laptop(self) -> None:
        other = self.store.seal_text("thinkpad", "ainda selada")
        old = self.store.seal_text("surface", "antiga")
        self.store.mark_delivered(old.id)
        voice = self.store.seal_voice("surface", "abc")
        text = self.store.seal_text("surface", "nova")
        sent = []
        args = ("--target", "surface", "--db", str(self.path))
        code, out, err = self.invoke(*args, "--json", sender=sent.append)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["delivered"], 2)
        self.assertEqual(self.store.list_pending(), [other])
        self.assertEqual(self.invoke(*args, sender=sent.append), (0, "", ""))
        self.assertEqual(json.loads(self.invoke(*args, "--json")[1])["delivered"], 0)
        self.assertEqual(sent, [voice, text])
        self.http.assert_not_called()

    def test_partial_failure_retries_only_failed_message(self) -> None:
        self.store.seal_text("surface", "primeira")
        bad = self.store.seal_voice("surface", "abc")
        self.store.seal_text("surface", "última")
        sender = Mock(side_effect=[None, RuntimeError(f"bot{self.token}/sendVoice"), None])
        code, out, err = self.invoke("--target", "surface", "--json", sender=sender)
        self.assertEqual(code, 1)
        self.assertIn(str(bad.id), err)
        self.assertEqual(json.loads(out)["failed"], 1)
        self.assertEqual(self.store.list_pending(), [bad])
        retry = Mock()
        self.assertEqual(self.invoke("--target", "surface", sender=retry)[0], 0)
        retry.assert_called_once_with(bad)
        self.assertEqual(self.store.list_pending(), [])

    def test_dry_run_without_credentials(self) -> None:
        os.environ.clear()
        msg = self.store.seal_text("surface", "segredo")
        sender = Mock()
        code, out, err = self.invoke("--db", str(self.path), "--target", "surface",
                                     "--dry-run", "--json", sender=sender)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["pending"], 1)
        self.assertNotIn(msg.text, out)
        self.assertEqual(self.store.list_pending(), [msg])
        sender.assert_not_called()
        self.http.assert_not_called()

    def test_ssh_allowlist_and_key_binding(self) -> None:
        for target in ("surface", "thinkpad"):
            for command in (target, f"deliver {target}"):
                os.environ["SSH_ORIGINAL_COMMAND"] = command
                code, out, _ = self.invoke("--json")
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["target"], target)
                self.assertEqual(self.invoke("--target", target)[0], 0)
        msg = self.store.seal_text("surface", "segredo")
        for command in ("", "deliver", "phone", "Surface", "deliver surface --json", "surface;id",
                        "deliver $(id)", "surface\n", "deliver surface && true", self.token):
            os.environ["SSH_ORIGINAL_COMMAND"] = command
            self.assertEqual(self.invoke()[0], 2)
            self.assertEqual(self.invoke("--target", "surface")[0], 2)
        os.environ["SSH_ORIGINAL_COMMAND"] = "deliver surface"
        self.assertEqual(self.invoke("--target", "thinkpad")[0], 2)
        del os.environ["SSH_ORIGINAL_COMMAND"]
        os.environ["SSH_CONNECTION"] = "ssh-session"
        self.assertEqual(self.invoke("--target", "surface")[0], 2)
        self.http.assert_not_called()
        self.assertEqual(self.store.list_pending(), [msg])

    def test_telegram_posts_and_timeout(self) -> None:
        self.store.seal_voice("surface", "abc", "Oi", "casa", 0)
        self.store.seal_text("surface", "Olá", created_at=0)
        self.store.seal_voice("surface", "def", "á" * 1024, created_at=0)
        self.assertEqual(self.invoke("--target", "surface", "--timeout", "3")[0], 0)
        voice, text, long_voice = self.http.call_args_list
        for call in (voice, text, long_voice):
            request = call.args[0]
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Content-type"), "application/json")
            self.assertEqual(json.loads(request.data)["chat_id"], 42)
            self.assertEqual(call.kwargs["timeout"], 3)
        self.assertTrue(voice.args[0].full_url.endswith("/sendVoice"))
        payload = json.loads(voice.args[0].data)
        self.assertEqual(payload["voice"], "abc")
        self.assertIn("casa · 01/01/1970 00:00 UTC\n\nOi", payload["caption"])
        self.assertTrue(text.args[0].full_url.endswith("/sendMessage"))
        body = json.loads(text.args[0].data)["text"]
        self.assertIn("Correio de outra cidade · surface", body)
        self.assertTrue(body.endswith("Olá"))
        self.assertEqual(json.loads(long_voice.args[0].data)["caption"], "á" * 1024)

    def test_unconfirmed_posts_stay_pending(self) -> None:
        msg = self.store.seal_text("surface", "segredo")
        response = self.http.return_value.__enter__.return_value
        response.read.side_effect = [b'{"ok":false}', b'invalid', OSError(self.token)]
        for _ in range(3):
            self.assertEqual(self.invoke("--target", "surface")[0], 1)
            self.assertEqual(self.store.list_pending(), [msg])

    def test_credentials_priority_and_invalid_config(self) -> None:
        os.environ["CREDENTIALS_DIRECTORY"] = str(self.path.parent)
        (self.path.parent / "telegram_token").write_text("credential\n")
        explicit = self.path.parent / "explicit"
        explicit.write_text("file\n")
        os.environ["TELEGRAM_TOKEN_FILE"] = str(explicit)
        self.assertEqual(deliver._token(), "file")
        explicit.write_text("")
        self.assertEqual(self.invoke("--target", "surface")[0], 2)
        del os.environ["TELEGRAM_TOKEN_FILE"]
        self.assertEqual(deliver._token(), "credential")
        del os.environ["CREDENTIALS_DIRECTORY"]
        self.assertEqual(deliver._token(), self.token)
        for value in ("", "0", "-1", "1,2", "+42"):
            os.environ["ALLOWED_TELEGRAM_CHAT_ID"] = value
            self.assertEqual(self.invoke("--target", "surface")[0], 2)
        os.environ["ALLOWED_TELEGRAM_CHAT_ID"] = "42"
        del os.environ["TELEGRAM_BOT_TOKEN"]
        self.assertEqual(self.invoke("--target", "surface")[0], 2)
        self.http.assert_not_called()

    def test_overlapping_logins_send_once(self) -> None:
        msg = self.store.seal_text("surface", "uma vez")
        sending = threading.Event()
        second_attempt = threading.Event()
        original_lock = CityMailStore._lock

        @contextmanager
        def lock(store: CityMailStore, scope: str) -> Iterator[None]:
            if scope == "surface" and sending.is_set():
                second_attempt.set()
            with original_lock(store, scope):
                yield

        def send(message: CityMailMessage) -> None:
            sending.set()
            self.assertTrue(second_attempt.wait(5))

        sender = Mock(side_effect=send)
        with patch.object(CityMailStore, "_lock", lock), ThreadPoolExecutor(2) as pool:
            first = pool.submit(deliver.main, ["--target", "surface"], sender=sender)
            self.assertTrue(sending.wait(5))
            second = pool.submit(deliver.main, ["--target", "surface"], sender=sender)
            self.assertEqual((first.result(), second.result()), (0, 0))
        sender.assert_called_once_with(msg)
        self.assertEqual(self.store.list_pending(), [])


class ClientTests(unittest.TestCase):
    def ping(self, **env: str) -> subprocess.CompletedProcess[str]:
        # No executable on PATH. The shell function is the only available ssh.
        return subprocess.run(
            ["/bin/bash", "-c", 'ssh() { printf "%s\\n" "$@"; return 255; }; source "$1"',
             "test", str(ROOT / "client/brina-city-mail-ping.sh")],
            env={"PATH": "/nonexistent", **env}, capture_output=True, text=True, check=False,
        )

    def test_single_ssh_and_offline_behavior(self) -> None:
        result = self.ping(CITY_MAIL_TARGET="surface", CITY_MAIL_SSH_KEY="/key with spaces")
        self.assertEqual(result.returncode, 0)
        args = result.stdout.splitlines()
        self.assertEqual(args[-2:], ["brina-mail@samsung-server.tailnet", "deliver surface"])
        for arg in ("BatchMode=yes", "StrictHostKeyChecking=accept-new", "ConnectTimeout=8",
                    "IdentitiesOnly=yes", "/key with spaces", "deliver surface"):
            self.assertEqual(args.count(arg), 1)
        self.assertTrue(result.stderr)
        strict = self.ping(CITY_MAIL_TARGET="thinkpad", CITY_MAIL_STRICT="1",
                           CITY_MAIL_HOST="server", CITY_MAIL_USER="user", CITY_MAIL_CONNECT_TIMEOUT="4")
        self.assertEqual(strict.returncode, 255)
        self.assertIn("ConnectTimeout=4", strict.stdout)
        self.assertNotIn("IdentitiesOnly", strict.stdout)
        self.assertEqual(strict.stdout.splitlines()[-2:], ["user@server", "deliver thinkpad"])
        for target in ("", "surface;id", "Thinkpad"):
            invalid = self.ping(CITY_MAIL_TARGET=target)
            self.assertEqual((invalid.returncode, invalid.stdout), (2, ""))

    def test_login_unit(self) -> None:
        unit = configparser.ConfigParser(interpolation=None)
        unit.read(ROOT / "client/brina-city-mail.service")
        service = unit["Service"]
        self.assertEqual(service["Type"], "oneshot")
        self.assertEqual(service["EnvironmentFile"], "-%h/.config/brina-city-mail.env")
        self.assertEqual(service["ExecStart"], "%h/.local/bin/brina-city-mail-ping.sh")
        self.assertEqual(service["TimeoutStartSec"], "20")
        self.assertEqual(service["SuccessExitStatus"], "0")
        self.assertNotIn("Restart", service)
        self.assertEqual(unit["Install"]["WantedBy"], "default.target")


if __name__ == "__main__":
    unittest.main()
