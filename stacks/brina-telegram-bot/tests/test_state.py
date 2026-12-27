"""Unit tests for state.py."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from state import StateStore


class TestStateStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "state.db"
        self.now = 1_766_700_000.0
        self.store = StateStore(self.db_path, retention_days=14, clock=lambda: self.now)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pragmas_journal_delete_and_full_sync(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            self.assertEqual(str(journal).lower(), "delete")
        finally:
            conn.close()

    def test_offset_roundtrip(self) -> None:
        self.assertEqual(self.store.get_update_offset(), 0)
        self.store.set_update_offset(42)
        self.assertEqual(self.store.get_update_offset(), 42)
        self.store.set_update_offset(99)
        self.assertEqual(self.store.get_update_offset(), 99)

    def test_ai_budget_rpm_and_daily_caps(self) -> None:
        r1 = self.store.reserve_ai_budget(
            model="m",
            reserved_tokens=100,
            reserved_microusd=1000,
            rate_limit_rpm=2,
            daily_max_requests=5,
            daily_max_tokens=1000,
            daily_max_microusd=5000,
        )
        self.assertTrue(r1.allowed)
        self.assertIsNotNone(r1.reservation_id)

        r2 = self.store.reserve_ai_budget(
            model="m",
            reserved_tokens=100,
            reserved_microusd=1000,
            rate_limit_rpm=2,
            daily_max_requests=5,
            daily_max_tokens=1000,
            daily_max_microusd=5000,
        )
        self.assertTrue(r2.allowed)

        # 3rd within 60s hits RPM cap
        r3 = self.store.reserve_ai_budget(
            model="m",
            reserved_tokens=100,
            reserved_microusd=1000,
            rate_limit_rpm=2,
            daily_max_requests=5,
            daily_max_tokens=1000,
            daily_max_microusd=5000,
        )
        self.assertFalse(r3.allowed)
        self.assertIn("req/min", r3.reason)

        # Advance past 60s and hit microUSD cap
        self.now += 61.0
        r4 = self.store.reserve_ai_budget(
            model="m",
            reserved_tokens=100,
            reserved_microusd=3500,
            rate_limit_rpm=2,
            daily_max_requests=5,
            daily_max_tokens=1000,
            daily_max_microusd=5000,
        )
        self.assertFalse(r4.allowed)
        self.assertIn("orçamento", r4.reason)

    def test_alert_dedup_and_test_bypass(self) -> None:
        self.assertTrue(self.store.can_send_alert("backup-failed", 1800))
        self.store.record_alert_sent("backup-failed")
        self.assertFalse(self.store.can_send_alert("backup-failed", 1800))

        self.now += 1799.0
        self.assertFalse(self.store.can_send_alert("backup-failed", 1800))
        self.now += 2.0
        self.assertTrue(self.store.can_send_alert("backup-failed", 1800))

        # 'test' event always bypasses dedup
        self.store.record_alert_sent("test")
        self.assertTrue(self.store.can_send_alert("test", 1800))

    def test_prune_old_records(self) -> None:
        self.store.record_alert_sent("cpu-hot")
        self.store.reserve_ai_budget(
            model="m",
            reserved_tokens=10,
            reserved_microusd=10,
            rate_limit_rpm=10,
            daily_max_requests=10,
            daily_max_tokens=1000,
            daily_max_microusd=1000,
        )
        self.now += 15 * 86400.0
        removed = self.store.prune_old_records()
        self.assertEqual(removed, 2)

    def test_pending_actions_confirm_cancel_and_expiry(self) -> None:
        aid = self.store.create_pending_action("gasto", {"amount_cents": 4290, "description": "mercado"}, ttl_seconds=600)
        status, payload = self.store.consume_pending_action(aid, "gasto", new_status="confirmed")
        self.assertEqual(status, "ok")
        self.assertEqual(payload, {"amount_cents": 4290, "description": "mercado"})
        # Second consume returns already-confirmed status
        status2, payload2 = self.store.consume_pending_action(aid, "gasto", new_status="confirmed")
        self.assertEqual(status2, "confirmed")
        self.assertIsNone(payload2)

        aid_exp = self.store.create_pending_action("gasto", {"amount_cents": 100, "description": "cafe"}, ttl_seconds=600)
        self.now += 601.0
        status_e, payload_e = self.store.consume_pending_action(aid_exp, "gasto", new_status="confirmed")
        self.assertEqual(status_e, "expired")
        self.assertIsNone(payload_e)

    def test_kv_meta_and_mtproto_cooldown(self) -> None:
        self.assertIsNone(self.store.get_meta("missing"))
        self.store.set_meta("k1", "v1")
        self.assertEqual(self.store.get_meta("k1"), "v1")
        self.store.set_meta("k1", "v2")
        self.assertEqual(self.store.get_meta("k1"), "v2")

        self.assertEqual(self.store.mtproto_cooldown_remaining(), 0)
        self.store.set_mtproto_cooldown_until(self.now + 300.0)
        self.assertEqual(self.store.mtproto_cooldown_remaining(), 300)
        self.now += 299.2
        self.assertEqual(self.store.mtproto_cooldown_remaining(), 1)
        self.now += 2.0
        self.assertEqual(self.store.mtproto_cooldown_remaining(), 0)

    def test_telegram_topics_replace_lookup_search(self) -> None:
        count = self.store.replace_telegram_topics(
            [
                ("2453023315", "Acervo Dev", "100", "Python Completo"),
                ("2453023315", "Acervo Dev", "200", "Rust 100% Prático"),
                ("999", "Livros", "10", "Docker & Kubernetes"),
            ]
        )
        self.assertEqual(count, 3)
        self.assertEqual(self.store.count_telegram_topics(), 3)

        # Lookup works with or without -100 prefix
        hit = self.store.lookup_telegram_topic("-1002453023315", "100")
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit["topic_title"], "Python Completo")
        self.assertIsNone(self.store.lookup_telegram_topic("2453023315", "9999"))

        # LIKE search escapes '%' literally
        self.assertEqual(len(self.store.search_telegram_topics("python")), 1)
        self.assertEqual(len(self.store.search_telegram_topics("100%")), 1)
        self.assertEqual(len(self.store.search_telegram_topics("acervo", limit=8)), 2)
        self.assertEqual(self.store.search_telegram_topics("   "), [])

    def test_topic_downloaded_msgs_tracking(self) -> None:
        self.assertEqual(self.store.get_topic_downloaded_ids("2453023315", "10333"), set())
        recorded = self.store.record_topic_downloaded_msgs(
            "-1002453023315",
            10333,
            [(101, "Aula 01.mp4"), (102, "Aula 02.mp4"), (103, "Apostila.zip.001")],
        )
        self.assertEqual(recorded, 3)
        self.assertEqual(
            self.store.get_topic_downloaded_ids("2453023315", "10333"),
            {101, 102, 103},
        )
        # Idempotent upsert
        self.assertEqual(
            self.store.record_topic_downloaded_msgs(
                2453023315,
                10333,
                [(102, "Aula 02 v2.mp4"), (104, "Aula 03.mp4")],
            ),
            2,
        )
        self.assertEqual(
            self.store.get_topic_downloaded_ids("-1002453023315", "10333"),
            {101, 102, 103, 104},
        )
        # Different topic is isolated
        self.assertEqual(self.store.get_topic_downloaded_ids("2453023315", "99999"), set())


if __name__ == "__main__":
    unittest.main()
