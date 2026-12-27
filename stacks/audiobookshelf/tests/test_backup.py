from __future__ import annotations

import datetime as dt
import fcntl
import importlib.util
import json
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "audiobookshelf-backup.py"
SPEC = importlib.util.spec_from_file_location("audiobookshelf_backup", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
abs_backup = importlib.util.module_from_spec(SPEC)
import sys
sys.modules[SPEC.name] = abs_backup
SPEC.loader.exec_module(abs_backup)


def create_sample_db(db_path: Path, *, wal: bool = True, podcasts: list[tuple] | None = None) -> None:
    conn = sqlite3.connect(str(db_path))
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY, title TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO books (title) VALUES ('Dom Casmurro')")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS podcasts (
            id TEXT PRIMARY KEY,
            title TEXT,
            autoDownloadEpisodes INTEGER,
            maxEpisodesToKeep INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS podcastEpisodes (
            id INTEGER PRIMARY KEY,
            podcastId TEXT
        )
        """
    )
    for pid, title, auto_dl, keep, ep_count in podcasts or []:
        conn.execute(
            "INSERT INTO podcasts (id, title, autoDownloadEpisodes, maxEpisodesToKeep) VALUES (?, ?, ?, ?)",
            (pid, title, int(auto_dl), keep),
        )
        for _ in range(ep_count):
            conn.execute("INSERT INTO podcastEpisodes (podcastId) VALUES (?)", (pid,))
    conn.commit()
    conn.close()


class AudiobookshelfBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.mount_point = self.root / "srv" / "dados"
        self.config_dir = self.root / "srv" / "local" / "config"
        self.backup_dir = self.mount_point / "backups" / "audiobookshelf"
        self.lock_file = self.root / "backup.lock"
        self.mount_point.mkdir(parents=True)
        self.config_dir.mkdir(parents=True)
        self.backup_dir.mkdir(parents=True)
        self.uuid = abs_backup.EXPECTED_HDD_UUID
        self.now = dt.datetime(2026, 12, 27, 4, 45, 0, tzinfo=dt.timezone.utc)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ok_probe(self, _path: Path):
        return abs_backup.MountInfo(uuid=self.uuid, fstype="ext4")

    def _bad_uuid_probe(self, _path: Path):
        return abs_backup.MountInfo(uuid="00000000-0000-0000-0000-000000000000", fstype="ext4")

    def test_backup_verify_and_restore_roundtrip(self) -> None:
        db = self.config_dir / "absdatabase.sqlite"
        create_sample_db(db, wal=True, podcasts=[("p1", "Tech Show", True, 5, 3)])
        (self.config_dir / "config.json").write_text('{"port": 13378}\n', encoding="utf-8")
        # Arquivos proibidos que NAO devem entrar no zip
        (self.config_dir / "track.mp3").write_bytes(b"fake-audio")
        (self.config_dir / "book.m4b").write_bytes(b"fake-audio")
        (self.config_dir / "absdatabase.sqlite-wal").write_bytes(b"wal-bytes")
        (self.config_dir / "absdatabase.sqlite-shm").write_bytes(b"shm-bytes")
        (self.config_dir / "cache").mkdir()
        (self.config_dir / "cache" / "cover.jpg").write_bytes(b"img")

        report = abs_backup.run_backup(
            config_dir=self.config_dir,
            backup_dir=self.backup_dir,
            mount_point=self.mount_point,
            lock_file=self.lock_file,
            mount_probe=self._ok_probe,
            now_fn=lambda: self.now,
        )
        archive = self.backup_dir / "latest.zip"
        self.assertTrue(archive.exists())
        self.assertEqual(report["db_checked"], 1)
        self.assertEqual(report["files_count"], 2)

        with zipfile.ZipFile(archive, "r") as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"config/absdatabase.sqlite", "config/config.json", "manifest.json"})
            restored = self.root / "restored.sqlite"
            restored.write_bytes(zf.read("config/absdatabase.sqlite"))

        conn = sqlite3.connect(str(restored))
        titles = [r[0] for r in conn.execute("SELECT title FROM books").fetchall()]
        conn.close()
        self.assertEqual(titles, ["Dom Casmurro"])

    def test_wal_hot_backup_with_concurrent_writes(self) -> None:
        db = self.config_dir / "absdatabase.sqlite"
        create_sample_db(db, wal=True)
        stop = threading.Event()
        errors: list[Exception] = []

        def writer() -> None:
            conn = sqlite3.connect(str(db), timeout=10)
            i = 0
            try:
                while not stop.is_set() and i < 100:
                    conn.execute("INSERT INTO books (title) VALUES (?)", (f"Book {i}",))
                    conn.commit()
                    i += 1
            except Exception as exc:  # pragma: no cover - surfaced by assertEqual
                errors.append(exc)
            finally:
                conn.close()

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            report = abs_backup.run_backup(
                config_dir=self.config_dir,
                backup_dir=self.backup_dir,
                mount_point=self.mount_point,
                lock_file=self.lock_file,
                mount_probe=self._ok_probe,
                now_fn=lambda: self.now,
            )
        finally:
            stop.set()
            thread.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(report["db_checked"], 1)

    def test_wrong_uuid_fails_closed(self) -> None:
        create_sample_db(self.config_dir / "absdatabase.sqlite")
        with self.assertRaisesRegex(abs_backup.BackupError, "UUID"):
            abs_backup.run_backup(
                config_dir=self.config_dir,
                backup_dir=self.backup_dir,
                mount_point=self.mount_point,
                lock_file=self.lock_file,
                mount_probe=self._bad_uuid_probe,
                now_fn=lambda: self.now,
            )

    def test_symlink_source_rejected(self) -> None:
        real_db = self.root / "outside.sqlite"
        create_sample_db(real_db)
        (self.config_dir / "absdatabase.sqlite").symlink_to(real_db)
        with self.assertRaisesRegex(abs_backup.BackupError, "symlink"):
            abs_backup.run_backup(
                config_dir=self.config_dir,
                backup_dir=self.backup_dir,
                mount_point=self.mount_point,
                lock_file=self.lock_file,
                mount_probe=self._ok_probe,
                now_fn=lambda: self.now,
            )

    def test_lock_contention_preserves_previous_archive(self) -> None:
        create_sample_db(self.config_dir / "absdatabase.sqlite")
        existing = self.backup_dir / "latest.zip"
        existing.write_bytes(b"previous-good-bytes")

        with self.lock_file.open("a+") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(abs_backup.BackupError, "Outro backup"):
                abs_backup.run_backup(
                    config_dir=self.config_dir,
                    backup_dir=self.backup_dir,
                    mount_point=self.mount_point,
                    lock_file=self.lock_file,
                    mount_probe=self._ok_probe,
                    now_fn=lambda: self.now,
                )
        self.assertEqual(existing.read_bytes(), b"previous-good-bytes")

    def test_stage_rejects_stale_and_future_archives(self) -> None:
        create_sample_db(self.config_dir / "absdatabase.sqlite")
        abs_backup.run_backup(
            config_dir=self.config_dir,
            backup_dir=self.backup_dir,
            mount_point=self.mount_point,
            lock_file=self.lock_file,
            mount_probe=self._ok_probe,
            now_fn=lambda: self.now,
        )
        staging = self.root / "staging"
        staging.mkdir()

        # Valido dentro da janela
        staged = abs_backup.run_stage(
            staging,
            backup_dir=self.backup_dir,
            mount_point=self.mount_point,
            mount_probe=self._ok_probe,
            now_fn=lambda: self.now + dt.timedelta(hours=1),
        )
        self.assertTrue(Path(staged["staged_path"]).exists())

        # Antigo (> 36h)
        with self.assertRaisesRegex(abs_backup.BackupError, "antigo"):
            abs_backup.run_stage(
                staging,
                backup_dir=self.backup_dir,
                mount_point=self.mount_point,
                mount_probe=self._ok_probe,
                now_fn=lambda: self.now + dt.timedelta(hours=37),
            )

        # Futuro (> 5 min)
        with self.assertRaisesRegex(abs_backup.BackupError, "futuro"):
            abs_backup.run_stage(
                staging,
                backup_dir=self.backup_dir,
                mount_point=self.mount_point,
                mount_probe=self._ok_probe,
                now_fn=lambda: self.now - dt.timedelta(minutes=10),
            )

    def test_verify_rejects_traversal_unexpected_media_and_oversize(self) -> None:
        bad_traversal = self.root / "traversal.zip"
        with zipfile.ZipFile(bad_traversal, "w") as zf:
            zf.writestr("../evil.txt", "boom")
        with self.assertRaisesRegex(abs_backup.BackupError, "allowlist"):
            abs_backup.verify_archive(bad_traversal, now_fn=lambda: self.now)

        bad_media = self.root / "media.zip"
        with zipfile.ZipFile(bad_media, "w") as zf:
            zf.writestr("config/podcast.mp3", b"audio")
        with self.assertRaisesRegex(abs_backup.BackupError, "allowlist"):
            abs_backup.verify_archive(bad_media, now_fn=lambda: self.now)

        oversize = self.root / "oversize.zip"
        oversize.write_bytes(b"x" * 1024)
        with self.assertRaisesRegex(abs_backup.BackupError, "limite rigido"):
            abs_backup.verify_archive(oversize, max_archive_bytes=512, now_fn=lambda: self.now)

    def test_verify_rejects_duplicate_and_corrupt_manifest(self) -> None:
        dup = self.root / "dup.zip"
        with zipfile.ZipFile(dup, "w") as zf:
            zf.writestr("manifest.json", "{}")
            zf.writestr("manifest.json", "{}")
        with self.assertRaisesRegex(abs_backup.BackupError, "duplicada"):
            abs_backup.verify_archive(dup, now_fn=lambda: self.now)

        corrupt = self.root / "corrupt.zip"
        corrupt.write_bytes(b"not-a-zip")
        with self.assertRaisesRegex(abs_backup.BackupError, "corrompido"):
            abs_backup.verify_archive(corrupt, now_fn=lambda: self.now)

    def test_podcast_retention_audit_warns_without_failing(self) -> None:
        db = self.config_dir / "absdatabase.sqlite"
        create_sample_db(
            db,
            wal=True,
            podcasts=[("p1", "Overflow Pod", True, 10, 7)],
        )
        report = abs_backup.run_backup(
            config_dir=self.config_dir,
            backup_dir=self.backup_dir,
            mount_point=self.mount_point,
            lock_file=self.lock_file,
            mount_probe=self._ok_probe,
            now_fn=lambda: self.now,
        )
        audit = report["podcast_audit"]
        self.assertTrue(audit["checked"])
        self.assertEqual(len(audit["warnings"]), 2)

    def test_backup_failure_preserves_previous_archive(self) -> None:
        existing = self.backup_dir / "latest.zip"
        existing.write_bytes(b"keep-me")
        # config_dir vazio -> falha antes de substituir latest.zip
        with self.assertRaisesRegex(abs_backup.BackupError, "Nenhum banco SQLite"):
            abs_backup.run_backup(
                config_dir=self.config_dir,
                backup_dir=self.backup_dir,
                mount_point=self.mount_point,
                lock_file=self.lock_file,
                mount_probe=self._ok_probe,
                now_fn=lambda: self.now,
            )
        self.assertEqual(existing.read_bytes(), b"keep-me")

    def test_allowlist_rules(self) -> None:
        self.assertTrue(abs_backup.is_safe_archive_member("manifest.json"))
        self.assertTrue(abs_backup.is_safe_archive_member("config/absdatabase.sqlite"))
        self.assertTrue(abs_backup.is_safe_archive_member("config/config.json"))
        self.assertFalse(abs_backup.is_safe_archive_member("config/absdatabase.sqlite-wal"))
        self.assertFalse(abs_backup.is_safe_archive_member("config/absdatabase.sqlite-shm"))
        self.assertFalse(abs_backup.is_safe_archive_member("audiobooks/book.m4b"))
        self.assertFalse(abs_backup.is_safe_archive_member("podcasts/ep.mp3"))
        self.assertFalse(abs_backup.is_safe_archive_member("metadata/cache/cover.jpg"))
        self.assertFalse(abs_backup.is_safe_archive_member("/etc/passwd"))
        self.assertFalse(abs_backup.is_safe_archive_member("config/../secret.json"))
        self.assertFalse(abs_backup.is_safe_archive_member("config\\absdatabase.sqlite"))


if __name__ == "__main__":
    unittest.main()
