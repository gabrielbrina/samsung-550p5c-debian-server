"""Unit tests for send_alert.py."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from send_alert import ALLOWED_EVENTS, send_alert_event


class _FakeClient:
    def __init__(self, sent: list[tuple[int, str]]) -> None:
        self._sent = sent

    def send_message(self, chat_id: int, text: str) -> None:
        self._sent.append((chat_id, text))


class TestSendAlert(unittest.TestCase):
    def test_rejects_unknown_event(self) -> None:
        rc = send_alert_event("not-an-event", env={})
        self.assertEqual(rc, 2)

    def test_expected_events_registered(self) -> None:
        for ev in (
            "test",
            "backup-failed",
            "backup-stale",
            "backup-ok",
            "hdd-missing",
            "hdd-smart",
            "ssd-smart",
            "disk-full",
            "cpu-hot",
            "health-recovered",
            "watchdog-stale",
        ):
            self.assertIn(ev, ALLOWED_EVENTS)

    def test_dedup_suppresses_duplicate_but_test_always_sends(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "telegram.token"
            token.write_text("tg-dummy", encoding="utf-8")
            db = Path(tmp) / "state.db"
            env = {
                "ALLOWED_TELEGRAM_CHAT_ID": "123456789",
                "TELEGRAM_TOKEN_FILE": str(token),
                "STATE_DB_PATH": str(db),
                "ALERT_DEDUP_SECONDS": "1800",
            }
            sent: list[tuple[int, str]] = []
            now = 1_766_700_000.0

            def factory(_t: str, _to: int) -> _FakeClient:
                return _FakeClient(sent)

            self.assertEqual(send_alert_event("backup-failed", env=env, client_factory=factory, clock=lambda: now), 0)
            self.assertEqual(len(sent), 1)

            # Second identical alert within 30m is suppressed (exit 0)
            self.assertEqual(send_alert_event("backup-failed", env=env, client_factory=factory, clock=lambda: now + 60), 0)
            self.assertEqual(len(sent), 1)

            # 'test' always sends
            self.assertEqual(send_alert_event("test", env=env, client_factory=factory, clock=lambda: now + 61), 0)
            self.assertEqual(send_alert_event("test", env=env, client_factory=factory, clock=lambda: now + 62), 0)
            self.assertEqual(len(sent), 3)

    def test_cpu_hot_includes_live_temperature_from_status_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "telegram.token"
            token.write_text("tg-dummy", encoding="utf-8")
            status = Path(tmp) / "status.json"
            status.write_text('{"cpu_c": 89.0, "healthy": false}', encoding="utf-8")
            db = Path(tmp) / "state.db"
            env = {
                "ALLOWED_TELEGRAM_CHAT_ID": "123456789",
                "TELEGRAM_TOKEN_FILE": str(token),
                "STATE_DB_PATH": str(db),
                "HEALTH_STATUS_PATH": str(status),
            }
            sent: list[tuple[int, str]] = []
            rc = send_alert_event("cpu-hot", env=env, client_factory=lambda _t, _to: _FakeClient(sent))
            self.assertEqual(rc, 0)
            self.assertEqual(len(sent), 1)
            self.assertIn("89.0°C", sent[0][1])


if __name__ == "__main__":
    unittest.main()
