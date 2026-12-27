"""Unit tests for Oráculo de papel."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import oracle


DAY = 86_400


class TestOracleStore(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "private" / "oracle.db"
        self.now = 1_766_700_000.5
        self.store = oracle.OracleStore(self.db_path, clock=lambda: self.now)

    def test_pragmas_index_and_persistence(self) -> None:
        prediction = self.store.seal_prediction("Duna", "foto")
        reopened = oracle.OracleStore(str(self.db_path))
        self.assertEqual(reopened.get_prediction(prediction.id), prediction)
        with closing(reopened._connect()) as conn:
            self.assertIsNone(conn.isolation_level)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            index = conn.execute("PRAGMA index_info(idx_oracle_predictions_sealed)")
            self.assertEqual([row["name"] for row in index], ["unsealed_at", "created_at", "id"])

    def test_seal_trims_fields(self) -> None:
        prediction = self.store.seal_prediction("  O Hobbit\n", "\tfoto  ", "  Um anel!  ")
        self.assertEqual(prediction.book_title, "O Hobbit")
        self.assertEqual(prediction.file_id, "foto")
        self.assertEqual(prediction.note, "Um anel!")
        self.assertEqual(prediction.created_at, self.now)
        self.assertIsNone(prediction.unsealed_at)
        self.assertEqual(self.store.get_prediction(prediction.id), prediction)

    def test_invalid_fields_are_not_stored(self) -> None:
        for fields in [
            (" \n", "foto", ""),
            ("Duna", "\t", ""),
            ("a" * 257, "foto", ""),
            ("Duna", "f" * 513, ""),
            ("Duna", "foto", "n" * 601),
        ]:
            with self.subTest(lengths=list(map(len, fields))), self.assertRaises(ValueError):
                self.store.seal_prediction(*fields)
        self.assertEqual(self.store.list_sealed(), [])

    def test_list_sealed_orders_by_time_then_id_and_limits_after_filtering(self) -> None:
        later = self.store.seal_prediction("Duna", "foto-1")
        self.now -= DAY
        opened = self.store.seal_prediction("Solaris", "foto-2")
        first = self.store.seal_prediction("O Hobbit", "foto-3")
        second = self.store.seal_prediction("Duna", "foto-4")
        self.store.unseal_prediction(opened.id)
        self.assertEqual(self.store.list_sealed(), [first, second, later])
        self.assertEqual(self.store.list_sealed(limit=2), [first, second])
        self.assertEqual(self.store.list_sealed(limit=0), [])

    def test_unseal_returns_photo_note_age_text_and_button(self) -> None:
        for elapsed, days, when in [
            (DAY - 1, 0, "hoje"),
            (DAY, 1, "após 1 dia"),
            (7 * DAY + 100, 7, "após 7 dias"),
        ]:
            with self.subTest(elapsed=elapsed):
                pred = self.store.seal_prediction("Duna", "foto-original", "Vai chover.")
                self.now += elapsed
                result = self.store.unseal_prediction(pred.id)
                self.assertEqual(result.id, pred.id)
                self.assertEqual(result.file_id, "foto-original")
                self.assertEqual(result.book_title, "Duna")
                self.assertEqual(result.note, "Vai chover.")
                self.assertEqual(result.created_at, pred.created_at)
                self.assertEqual(result.unsealed_at, self.now)
                self.assertFalse(result.already_unsealed)
                self.assertEqual(result.age_days, days)
                self.assertEqual(
                    result.text,
                    f"🔓 Oráculo de papel · Duna\nPrevisão revelada {when}.\n\nVai chover.",
                )
                button = {
                    "text": "🔓 Terminei / Revelar",
                    "callback_data": f"oracle:unseal:{pred.id}",
                }
                self.assertEqual(result.reply_markup, {"inline_keyboard": [[button]]})
                self.assertEqual(oracle.build_unseal_markup(pred.id), result.reply_markup)

    def test_second_reveal_keeps_original_time_and_age_after_reopening(self) -> None:
        pred = self.store.seal_prediction("Duna", "foto")
        self.now += DAY
        first = self.store.unseal_prediction(pred.id)
        self.now += 10 * DAY
        reopened = oracle.OracleStore(self.db_path, clock=lambda: self.now)
        again = reopened.unseal_prediction(pred.id)
        self.assertTrue(again.already_unsealed)
        self.assertEqual(again.unsealed_at, first.unsealed_at)
        self.assertEqual(again.age_days, 1)
        self.assertIn("já revelada após 1 dia", again.text)
        saved = reopened.get_prediction(pred.id)
        self.assertEqual(saved.unsealed_at, first.unsealed_at)
        self.assertEqual(saved.age_days(self.now), 1)
        self.assertEqual(reopened.list_sealed(), [])

    def test_concurrent_reveals_have_one_first_reader(self) -> None:
        pred = self.store.seal_prediction("Duna", "foto")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.store.unseal_prediction, [pred.id, pred.id]))
        self.assertCountEqual([r.already_unsealed for r in results], [False, True])

    def test_invalid_and_missing_ids(self) -> None:
        for pred_id in (0, -1, True, 1.5, "1", 2**63):
            with self.subTest(pred_id=pred_id), self.assertRaises(ValueError):
                self.store.unseal_prediction(pred_id)
        self.assertIsNone(self.store.get_prediction(42))
        with self.assertRaises(LookupError):
            self.store.unseal_prediction(42)

    def test_convenience_functions_and_path_precedence(self) -> None:
        env_db = self.db_path.with_name("env.db")
        state_db = self.db_path.with_name("state.db")
        env = {"ORACLE_DB_PATH": str(env_db), "STATE_DB_PATH": str(state_db)}
        with patch.dict(os.environ, env):
            explicit = oracle.seal_prediction("Duna", "a", db_path=self.db_path, clock=lambda: 0)
            default = oracle.seal_prediction("Solaris", "b", "Lua", clock=lambda: DAY)
            self.assertEqual(oracle.list_sealed(db_path=self.db_path), [explicit])
            self.assertEqual(oracle.list_sealed(), [default])
            self.assertEqual(oracle.list_sealed(limit=0), [])
            result = oracle.unseal_prediction(explicit.id, db_path=self.db_path, clock=lambda: DAY)
            self.assertEqual(result.age_days, 1)
            self.assertEqual(oracle.unseal_prediction(default.id, clock=lambda: DAY).note, "Lua")
            self.assertEqual(oracle.list_sealed(), [])
            self.assertFalse(state_db.exists())
            del os.environ["ORACLE_DB_PATH"]
            fallback = oracle.seal_prediction("O Hobbit", "c")
            self.assertEqual(oracle.list_sealed(db_path=state_db), [fallback])


class TestOracleFormatting(unittest.TestCase):
    def test_age_and_empty_list(self) -> None:
        self.assertEqual(oracle.format_age_ptbr(0), "hoje")
        self.assertEqual(oracle.format_age_ptbr(1), "1 dia")
        self.assertEqual(oracle.format_age_ptbr(3), "3 dias")
        self.assertEqual(oracle.format_sealed_list([]), "Nenhuma previsão selada por enquanto.")

    def test_sealed_messages_hide_note_and_photo(self) -> None:
        first = oracle.OraclePrediction(7, "Duna", "foto", "spoiler", 0)
        second = oracle.OraclePrediction(8, "Solaris", "foto", "spoiler", DAY)
        single = oracle.format_sealed_text(first, now=0)
        self.assertIn("#7 · Duna · selada hoje", single)
        listing = oracle.format_sealed_list([first, second], now=2 * DAY)
        self.assertEqual(
            listing.splitlines(),
            ["🔒 Previsões seladas", "#7 · Duna · selada há 2 dias", "#8 · Solaris · selada há 1 dia"],
        )
        for text in (single, listing):
            self.assertNotIn("spoiler", text)
            self.assertNotIn("foto", text)

    def test_same_day_repeat_does_not_say_today(self) -> None:
        text = oracle.format_unsealed_text("Duna", 0, already_unsealed=True)
        self.assertTrue(text.endswith("Previsão já revelada no mesmo dia."))


class TestFinishedBooks(unittest.TestCase):
    def test_normalized_exact_match_preserves_titles(self) -> None:
        titles = ["O Coração — das Trevas!", "Dom Casmurro"]
        original = titles.copy()
        self.assertTrue(oracle.is_book_finished("  O CORACAO   das trevas ", titles))
        self.assertFalse(oracle.is_book_finished("Coração", titles))
        self.assertFalse(oracle.is_book_finished("Dom Casmurro II", titles))
        self.assertFalse(oracle.is_book_finished("", [""]))
        self.assertFalse(oracle.is_book_finished(" ... ", titles))
        self.assertEqual(titles, original)

    def test_read_only_lookup_filters_status_and_escapes_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "livros #1?.db"
            with closing(sqlite3.connect(path, isolation_level=None)) as conn:
                conn.execute("CREATE TABLE books (title TEXT, status TEXT)")
                conn.executemany(
                    "INSERT INTO books VALUES (?, ?)",
                    [("O Alienista", "Concluído"), ("Duna", "reading"), ("Ética", "READ")],
                )
            with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
                self.assertTrue(oracle.is_book_finished_in_sqlite("o-alienista", path))
                self.assertEqual(connect.call_args.args[0], path.as_uri() + "?mode=ro")
                self.assertTrue(connect.call_args.kwargs["uri"])
            self.assertTrue(oracle.is_book_finished_in_sqlite("Etica", path))
            self.assertFalse(oracle.is_book_finished_in_sqlite("Duna", path))
            self.assertFalse(oracle.is_book_finished_in_sqlite("Alienista", path))
            self.assertFalse(oracle.is_book_finished_in_sqlite("Ética", path, table="missing"))
            self.assertTrue(
                oracle.is_book_finished_in_sqlite("Duna", path, finished_values=["reading"])
            )

    def test_missing_database_is_not_created_and_identifiers_are_validated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.db"
            self.assertFalse(oracle.is_book_finished_in_sqlite("Duna", path))
            for key in ("table", "title_column", "status_column"):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    oracle.is_book_finished_in_sqlite("Duna", path, **{key: "books; --"})
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
