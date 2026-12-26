from __future__ import annotations

import datetime as dt
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STACK_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = STACK_DIR / "scripts"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

sys.path.insert(0, str(SCRIPTS_DIR))
import health  # noqa: E402


class HealthScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = health.config_from_env()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "health.py"), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_healthy_fixture_exits_zero_and_matches_schema(self) -> None:
        proc = self._run_cli("--dry-run", "--fixture", str(FIXTURES_DIR / "healthy.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema"], 1)
        self.assertTrue(data["healthy"])
        self.assertEqual(data["alerts"], [])
        self.assertTrue(data["hdd"]["mounted"])
        self.assertTrue(data["hdd"]["uuid_ok"])
        self.assertTrue(data["backup"]["brinabooks_ok"])
        self.assertTrue(data["backup"]["pcloud_verified"])
        self.assertTrue(data["backup"]["pcloud_complete"])
        self.assertLessEqual(len(proc.stdout.encode("utf-8")), health.MAX_JSON_BYTES)

    def test_stale_fixture_flags_backups_and_exits_nonzero(self) -> None:
        proc = self._run_cli("--dry-run", "--fixture", str(FIXTURES_DIR / "stale.json"))
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["healthy"])
        self.assertIn("backup_brinabooks_failed_or_stale", data["alerts"])
        self.assertIn("backup_pcloud_unverified", data["alerts"])

    def test_failed_fixture_flags_cpu_disk_uuid_and_incomplete_backup(self) -> None:
        proc = self._run_cli("--dry-run", "--fixture", str(FIXTURES_DIR / "failed.json"))
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["healthy"])
        self.assertTrue(any(a.startswith("cpu_critical:") for a in data["alerts"]))
        self.assertTrue(any(a.startswith("ssd_disk_critical:") for a in data["alerts"]))
        self.assertIn("hdd_uuid_mismatch", data["alerts"])
        self.assertIn("backup_pcloud_incomplete", data["alerts"])

    def test_smart_failing_fixture_flags_hdd_smart(self) -> None:
        proc = self._run_cli("--dry-run", "--fixture", str(FIXTURES_DIR / "smart-failing.json"))
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["healthy"])
        self.assertIn("hdd_smart_failed", data["alerts"])

    def test_atomic_write_permissions_and_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "status.json"
            proc = self._run_cli(
                "--output", str(out), "--fixture", str(FIXTURES_DIR / "healthy.json")
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())
            mode = stat.S_IMODE(out.stat().st_mode)
            self.assertEqual(mode, 0o644)
            self.assertLessEqual(out.stat().st_size, health.MAX_JSON_BYTES)

    def test_check_brinabooks_backup_fresh_vs_stale(self) -> None:
        now = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "2026-12-25-043501"
            run_dir.mkdir()
            fresh_ts = (now - dt.timedelta(hours=4)).timestamp()
            os.utime(run_dir, (fresh_ts, fresh_ts))
            ok, latest = health.check_brinabooks_backup(tmp, 26, now)
            self.assertTrue(ok)
            self.assertEqual(latest, "2026-12-25-043501")

            stale_ts = (now - dt.timedelta(hours=40)).timestamp()
            os.utime(run_dir, (stale_ts, stale_ts))
            ok, latest = health.check_brinabooks_backup(tmp, 26, now)
            self.assertFalse(ok)
            self.assertEqual(latest, "2026-12-25-043501")

    def test_check_pcloud_backup_requires_verified_and_journal_complete(self) -> None:
        now = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "2026-12-25-050002"
            run_dir.mkdir()
            (run_dir / "SHA256SUMS").write_text("abc  file\n", encoding="utf-8")
            verified = run_dir / ".verified"
            verified.write_text(now.isoformat(), encoding="utf-8")
            ts = (now - dt.timedelta(hours=2)).timestamp()
            os.utime(verified, (ts, ts))

            res_incomplete = health.check_pcloud_backup(
                tmp, 26, now, journal_checker=lambda _rid: False
            )
            self.assertTrue(res_incomplete["pcloud_verified"])
            self.assertFalse(res_incomplete["pcloud_complete"])

            res_complete = health.check_pcloud_backup(
                tmp, 26, now, journal_checker=lambda rid: rid == "2026-12-25-050002"
            )
            self.assertTrue(res_complete["pcloud_verified"])
            self.assertTrue(res_complete["pcloud_complete"])


if __name__ == "__main__":
    unittest.main()
