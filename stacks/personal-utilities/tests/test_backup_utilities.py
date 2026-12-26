"""Unit tests for bounded Personal Utilities backup helper."""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import backup_utilities  # noqa: E402


def _create_homebox_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('Router'), ('SSD')")
        conn.commit()
    finally:
        conn.close()


class TestBackupUtilities(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="pu-backup-test-"))
        self.homebox_db = self.tmpdir / "homebox" / "homebox.db"
        self.homebox_db.parent.mkdir(parents=True)
        _create_homebox_db(self.homebox_db)

        self.cd_dir = self.tmpdir / "changedetection"
        self.cd_dir.mkdir()
        self.stage_dir = self.tmpdir / "staging"

        self.valid_uuid = "12345678-1234-4234-8234-1234567890ab"
        uuid_dir = self.cd_dir / self.valid_uuid
        uuid_dir.mkdir()
        (self.cd_dir / "changedetection.json").write_text('{"settings": {}}', encoding="utf-8")
        (uuid_dir / "watch.json").write_text('{"url": "https://example.org"}', encoding="utf-8")
        (uuid_dir / "tag.json").write_text('{"title": "omarchy"}', encoding="utf-8")

        # Files that MUST be excluded by the positive allowlist
        (uuid_dir / "history.txt").write_text("excluded", encoding="utf-8")
        (uuid_dir / "snapshot.br").write_bytes(b"excluded")
        (uuid_dir / "screenshot.png").write_bytes(b"excluded")
        (uuid_dir / "archive.gz").write_bytes(b"excluded")
        bad_dir = self.cd_dir / "not-a-uuid"
        bad_dir.mkdir()
        (bad_dir / "watch.json").write_text('{"url": "https://ignored.example"}', encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_homebox_hot_backup_succeeds(self) -> None:
        dst = self.stage_dir / "homebox" / "homebox.db"
        res = backup_utilities.backup_homebox_db(self.homebox_db, dst)
        self.assertTrue(dst.is_file())
        self.assertGreater(int(res["bytes"]), 0)
        self.assertEqual(res["tables"], 1)

    def test_homebox_backup_rejects_oversized_db(self) -> None:
        dst = self.stage_dir / "homebox" / "homebox.db"
        with self.assertRaises(ValueError):
            backup_utilities.backup_homebox_db(self.homebox_db, dst, max_bytes=1024)

    def test_homebox_backup_rejects_symlink(self) -> None:
        link = self.tmpdir / "homebox-link.db"
        link.symlink_to(self.homebox_db)
        with self.assertRaises(ValueError):
            backup_utilities.backup_homebox_db(link, self.stage_dir / "homebox.db")

    def test_changedetection_allowlist_filters_strictly(self) -> None:
        dst = self.stage_dir / "changedetection"
        res = backup_utilities.stage_changedetection_allowlist(self.cd_dir, dst)
        self.assertEqual(res["files"], 3)
        self.assertTrue((dst / "changedetection.json").is_file())
        self.assertTrue((dst / self.valid_uuid / "watch.json").is_file())
        self.assertTrue((dst / self.valid_uuid / "tag.json").is_file())
        self.assertFalse((dst / self.valid_uuid / "history.txt").exists())
        self.assertFalse((dst / self.valid_uuid / "snapshot.br").exists())
        self.assertFalse((dst / self.valid_uuid / "screenshot.png").exists())
        self.assertFalse((dst / self.valid_uuid / "archive.gz").exists())
        self.assertFalse((dst / "not-a-uuid").exists())

    def test_changedetection_allowlist_rejects_symlinked_watch(self) -> None:
        target = self.tmpdir / "secret.json"
        target.write_text('{"secret": true}', encoding="utf-8")
        watch = self.cd_dir / self.valid_uuid / "watch.json"
        watch.unlink()
        watch.symlink_to(target)
        with self.assertRaises(ValueError):
            backup_utilities.stage_changedetection_allowlist(
                self.cd_dir, self.stage_dir / "changedetection", retries=1
            )

    def test_changedetection_allowlist_rejects_invalid_json(self) -> None:
        (self.cd_dir / self.valid_uuid / "watch.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            backup_utilities.stage_changedetection_allowlist(
                self.cd_dir, self.stage_dir / "changedetection", retries=1
            )

    def test_changedetection_allowlist_enforces_size_cap(self) -> None:
        with self.assertRaises(ValueError):
            backup_utilities.stage_changedetection_allowlist(
                self.cd_dir,
                self.stage_dir / "changedetection",
                max_total_bytes=16,
            )


if __name__ == "__main__":
    unittest.main()
