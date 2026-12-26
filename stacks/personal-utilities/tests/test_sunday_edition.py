"""Unit tests for BRINA Sunday Edition generator."""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(SCRIPT_DIR))

import sunday_edition  # noqa: E402


def _create_sample_catalog(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE books (
                id TEXT PRIMARY KEY,
                title TEXT,
                author TEXT,
                fmt TEXT,
                kind TEXT,
                added TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO books VALUES (?, ?, ?, ?, ?, ?)",
            ("1", "Clean <Systems> & Craft", "Alice & Bob", "epub", "book", "2026-12-20"),
        )
        conn.execute(
            "INSERT INTO books VALUES (?, ?, ?, ?, ?, ?)",
            ("2", "SQLite in Practice", "Carl Gauss", "pdf", "article", "2026-12-22"),
        )
        conn.commit()
    finally:
        conn.close()


class TestSundayEdition(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="brina-sunday-test-"))
        self.catalog = self.tmpdir / "catalog.sqlite3"
        self.out_dir = self.tmpdir / "sunday-edition"
        self.readwise_fixture = FIXTURES_DIR / "readwise.csv"
        _create_sample_catalog(self.catalog)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_generates_epub3_and_pdf_with_escaping(self) -> None:
        result = sunday_edition.generate_sunday_edition(
            catalog_db=self.catalog,
            readwise_csv=self.readwise_fixture,
            output_dir=self.out_dir,
            edition_date="2026-12-27",
        )
        self.assertEqual(result["status"], "generated")
        self.assertEqual(result["books_count"], 2)
        self.assertEqual(result["highlights_count"], 3)

        epub_path = Path(str(result["epub"]))
        pdf_path = Path(str(result["pdf"]))
        done_path = Path(str(result["done"]))
        self.assertTrue(epub_path.is_file())
        self.assertTrue(pdf_path.is_file())
        self.assertTrue(done_path.is_file())

        # Verify EPUB 3 structure: mimetype must be first and uncompressed.
        with zipfile.ZipFile(epub_path, "r") as zf:
            infos = zf.infolist()
            self.assertEqual(infos[0].filename, "mimetype")
            self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
            self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
            chapter = zf.read("OEBPS/chapter.xhtml").decode("utf-8")
            self.assertIn("Clean &lt;Systems&gt; &amp; Craft", chapter)
            self.assertIn("&lt;tag&gt; &amp; &quot;quotes&quot;", chapter)
            self.assertNotIn("<tag>", chapter)

        # Verify PDF header.
        self.assertTrue(pdf_path.read_bytes().startswith(b"%PDF-"))

    def test_idempotent_unless_forced(self) -> None:
        first = sunday_edition.generate_sunday_edition(
            catalog_db=self.catalog,
            readwise_csv=self.readwise_fixture,
            output_dir=self.out_dir,
            edition_date="2026-12-27",
        )
        self.assertEqual(first["status"], "generated")

        second = sunday_edition.generate_sunday_edition(
            catalog_db=self.catalog,
            readwise_csv=self.readwise_fixture,
            output_dir=self.out_dir,
            edition_date="2026-12-27",
        )
        self.assertEqual(second["status"], "skipped")

        third = sunday_edition.generate_sunday_edition(
            catalog_db=self.catalog,
            readwise_csv=self.readwise_fixture,
            output_dir=self.out_dir,
            edition_date="2026-12-27",
            force=True,
        )
        self.assertEqual(third["status"], "generated")

    def test_degrades_gracefully_when_readwise_missing(self) -> None:
        result = sunday_edition.generate_sunday_edition(
            catalog_db=self.catalog,
            readwise_csv=self.tmpdir / "missing.csv",
            output_dir=self.out_dir,
            edition_date="2026-12-27",
        )
        self.assertEqual(result["status"], "generated")
        self.assertTrue(result["books_available"])
        self.assertFalse(result["highlights_available"])

    def test_fails_when_both_sources_missing(self) -> None:
        with self.assertRaises(RuntimeError):
            sunday_edition.generate_sunday_edition(
                catalog_db=self.tmpdir / "missing.sqlite3",
                readwise_csv=self.tmpdir / "missing.csv",
                output_dir=self.out_dir,
                edition_date="2026-12-27",
            )

    def test_skips_oversized_csv(self) -> None:
        big_csv = self.tmpdir / "big.csv"
        big_csv.write_bytes(b"a" * 100)
        with mock.patch.object(sunday_edition, "MAX_CSV_BYTES", 50):
            entries, available = sunday_edition.load_readwise_highlights(big_csv)
        self.assertEqual(entries, [])
        self.assertFalse(available)

    def test_rejects_unmounted_data_mount(self) -> None:
        fake_mount = self.tmpdir / "not-mounted"
        fake_mount.mkdir()
        with self.assertRaises(RuntimeError):
            sunday_edition.validate_output_location(
                fake_mount / "sunday-edition",
                fake_mount,
                None,
            )

    def test_rejects_symlink_output_dir(self) -> None:
        real_dir = self.tmpdir / "real"
        real_dir.mkdir()
        link_dir = self.tmpdir / "link"
        link_dir.symlink_to(real_dir)
        with self.assertRaises(RuntimeError):
            sunday_edition.validate_output_location(link_dir, None, None)


if __name__ == "__main__":
    unittest.main()
