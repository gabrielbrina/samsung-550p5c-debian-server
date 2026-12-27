from __future__ import annotations

import datetime as dt
import importlib.util
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STACK_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = STACK_DIR / "scripts"
SYSTEMD_DIR = STACK_DIR / "systemd"
BRIDGE_PATH = SCRIPTS_DIR / "health-alert-bridge.py"

spec = importlib.util.spec_from_file_location("health_alert_bridge", BRIDGE_PATH)
assert spec is not None and spec.loader is not None
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def _write_status(path: Path, *, generated_at: dt.datetime, alerts: list[str]) -> None:
    payload = {
        "schema": 1,
        "generated_at": generated_at.isoformat(),
        "healthy": len(alerts) == 0,
        "alerts": alerts,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class AlertBridgeTests(unittest.TestCase):
    def test_alert_mappings_cover_all_allowlisted_events(self) -> None:
        cases = {
            "cpu_warn:82.5C": "cpu-hot",
            "cpu_critical:93.0C": "cpu-hot",
            "hdd_smart_failed": "hdd-smart",
            "ssd_smart_failed": "ssd-smart",
            "hdd_not_mounted": "hdd-missing",
            "hdd_uuid_mismatch": "hdd-missing",
            "ssd_disk_warn:86.0%": "disk-full",
            "ssd_disk_critical:96.2%": "disk-full",
            "hdd_disk_warn:88.0%": "disk-full",
            "hdd_disk_critical:97.1%": "disk-full",
            "backup_brinabooks_failed_or_stale": "backup-stale",
            "backup_pcloud_unverified": "backup-stale",
            "backup_pcloud_incomplete": "backup-stale",
        }
        for raw, expected in cases.items():
            mapped = bridge.map_alert_to_event(raw)
            self.assertEqual(mapped, expected, f"Failed mapping for {raw}")
            self.assertIn(mapped, bridge.ALLOWED_EVENTS)
        self.assertIsNone(bridge.map_alert_to_event("unknown_alert"))

    def test_missing_corrupt_or_stale_status_triggers_watchdog_stale(self) -> None:
        now = dt.datetime(2026, 12, 27, 18, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            self.assertEqual(
                bridge.evaluate_active_events(str(missing), now=now, max_stale_seconds=900),
                {"watchdog-stale"},
            )

            corrupt = Path(tmp) / "corrupt.json"
            corrupt.write_text("{not-json", encoding="utf-8")
            self.assertEqual(
                bridge.evaluate_active_events(str(corrupt), now=now, max_stale_seconds=900),
                {"watchdog-stale"},
            )

            stale = Path(tmp) / "stale.json"
            _write_status(stale, generated_at=now - dt.timedelta(seconds=901), alerts=[])
            self.assertEqual(
                bridge.evaluate_active_events(str(stale), now=now, max_stale_seconds=900),
                {"watchdog-stale"},
            )

            fresh = Path(tmp) / "fresh.json"
            _write_status(fresh, generated_at=now - dt.timedelta(seconds=900), alerts=[])
            self.assertEqual(
                bridge.evaluate_active_events(str(fresh), now=now, max_stale_seconds=900),
                set(),
            )

    def test_state_transitions_and_recovery_deduplication(self) -> None:
        now = dt.datetime(2026, 12, 27, 18, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            status_path = Path(tmp) / "status.json"
            state_path = Path(tmp) / "alert-state.json"
            calls: list[str] = []

            def fake_sender(_bin: str, event: str) -> bool:
                calls.append(event)
                return True

            # 1. Initial healthy -> no alerts sent.
            _write_status(status_path, generated_at=now, alerts=[])
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now,
                sender=fake_sender,
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])
            self.assertEqual(report["sent"], [])
            self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)

            # 2. Transition healthy -> cpu-hot + hdd-missing.
            _write_status(
                status_path,
                generated_at=now + dt.timedelta(minutes=1),
                alerts=["cpu_critical:92.0C", "hdd_not_mounted"],
            )
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=1),
                sender=fake_sender,
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, ["cpu-hot", "hdd-missing"])

            # 3. Same active alerts -> no duplicates.
            calls.clear()
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=2),
                sender=fake_sender,
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])

            # 4. Partial recovery (hdd-missing cleared, cpu-hot remains) -> no health-recovered.
            _write_status(
                status_path,
                generated_at=now + dt.timedelta(minutes=3),
                alerts=["cpu_warn:81.0C"],
            )
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=3),
                sender=fake_sender,
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])

            # 5. Full recovery -> fires health-recovered once and clears state.
            _write_status(
                status_path,
                generated_at=now + dt.timedelta(minutes=4),
                alerts=[],
            )
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=4),
                sender=fake_sender,
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, ["health-recovered"])
            self.assertEqual(bridge.load_state(str(state_path)), set())

            # 6. Stays healthy -> no repeat health-recovered.
            calls.clear()
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=5),
                sender=fake_sender,
            )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])

    def test_failed_dispatch_retries_next_run(self) -> None:
        now = dt.datetime(2026, 12, 27, 18, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            status_path = Path(tmp) / "status.json"
            state_path = Path(tmp) / "alert-state.json"
            _write_status(status_path, generated_at=now, alerts=["hdd_smart_failed"])

            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now,
                sender=lambda _b, _e: False,
            )
            self.assertEqual(code, 1)
            self.assertEqual(report["failed"], ["hdd-smart"])
            self.assertEqual(bridge.load_state(str(state_path)), set())

            # Next run retries and succeeds.
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=1),
                sender=lambda _b, _e: True,
            )
            self.assertEqual(code, 0)
            self.assertEqual(report["sent"], ["hdd-smart"])
            self.assertEqual(bridge.load_state(str(state_path)), {"hdd-smart"})

            # Failed recovery keeps previous state so it retries.
            _write_status(status_path, generated_at=now + dt.timedelta(minutes=2), alerts=[])
            code, report = bridge.process_once(
                status_path=str(status_path),
                state_path=str(state_path),
                alert_bin="/usr/local/sbin/brina-alert",
                now=now + dt.timedelta(minutes=2),
                sender=lambda _b, _e: False,
            )
            self.assertEqual(code, 1)
            self.assertEqual(report["failed"], ["health-recovered"])
            self.assertEqual(bridge.load_state(str(state_path)), {"hdd-smart"})

    def test_dry_run_cli_does_not_write_state(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            status_path = Path(tmp) / "status.json"
            state_path = Path(tmp) / "alert-state.json"
            _write_status(status_path, generated_at=now, alerts=["backup_pcloud_unverified"])
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(BRIDGE_PATH),
                    "--status",
                    str(status_path),
                    "--state",
                    str(state_path),
                    "--alert-bin",
                    "/nonexistent/brina-alert",
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["planned"], ["backup-stale"])
            self.assertFalse(state_path.exists())

    def test_systemd_units_do_not_require_srv_dados(self) -> None:
        svc = (SYSTEMD_DIR / "brina-health-alert.service").read_text(encoding="utf-8")
        self.assertNotIn("RequiresMountsFor=/srv/dados", svc)
        self.assertNotIn("AssertPathIsMountPoint=/srv/dados", svc)
        self.assertNotIn("BindsTo=srv-dados.mount", svc)
        self.assertIn("health-alert-bridge.py", svc)
        self.assertIn("/usr/local/sbin/brina-alert", svc)
        self.assertIn("StateDirectory=brina-health", svc)

        tmr = (SYSTEMD_DIR / "brina-health-alert.timer").read_text(encoding="utf-8")
        self.assertIn("OnBootSec=2min", tmr)
        self.assertIn("OnUnitActiveSec=1min", tmr)
        self.assertIn("Unit=brina-health-alert.service", tmr)


if __name__ == "__main__":
    unittest.main()
