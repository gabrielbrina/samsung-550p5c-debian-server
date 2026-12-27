#!/usr/bin/env python3
"""BRINA health -> Telegram alert bridge (Python stdlib only).

Reads /run/brina-health/public/status.json, maps health alerts to the
/usr/local/sbin/brina-alert allowlist, detects stale/missing status snapshots
(> max_stale_seconds -> watchdog-stale), and triggers alerts on state
transitions persisted atomically in /var/lib/brina-health/alert-state.json.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

DEFAULT_STATUS_PATH = "/run/brina-health/public/status.json"
DEFAULT_STATE_PATH = "/var/lib/brina-health/alert-state.json"
DEFAULT_ALERT_BIN = "/usr/local/sbin/brina-alert"
DEFAULT_MAX_STALE_SECONDS = 900

ALLOWED_EVENTS = frozenset(
    {
        "cpu-hot",
        "hdd-smart",
        "ssd-smart",
        "hdd-missing",
        "disk-full",
        "backup-stale",
        "watchdog-stale",
        "health-recovered",
    }
)


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    normalized = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def map_alert_to_event(alert: str) -> str | None:
    """Map a single status.json alert string to an allowlisted brina-alert event."""
    if not isinstance(alert, str):
        return None
    a = alert.strip()
    if a.startswith("cpu_critical:") or a.startswith("cpu_warn:"):
        return "cpu-hot"
    if a == "hdd_smart_failed":
        return "hdd-smart"
    if a == "ssd_smart_failed":
        return "ssd-smart"
    if a in ("hdd_not_mounted", "hdd_uuid_mismatch"):
        return "hdd-missing"
    if a.startswith(("ssd_disk_critical:", "ssd_disk_warn:", "hdd_disk_critical:", "hdd_disk_warn:")):
        return "disk-full"
    if a in (
        "backup_brinabooks_failed_or_stale",
        "backup_pcloud_unverified",
        "backup_pcloud_incomplete",
    ):
        return "backup-stale"
    return None


def evaluate_active_events(
    status_path: str,
    *,
    now: dt.datetime | None = None,
    max_stale_seconds: int = DEFAULT_MAX_STALE_SECONDS,
) -> set[str]:
    """Read status.json and return the active set of allowlisted alert events."""
    current = now or utc_now()
    p = Path(status_path)
    if not p.is_file() or p.is_symlink():
        return {"watchdog-stale"}

    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"watchdog-stale"}

    if not isinstance(payload, dict):
        return {"watchdog-stale"}

    generated_at = parse_iso(payload.get("generated_at"))
    if generated_at is None:
        return {"watchdog-stale"}

    age_s = (current - generated_at).total_seconds()
    if age_s > max_stale_seconds or age_s < -300:
        return {"watchdog-stale"}

    raw_alerts = payload.get("alerts")
    if not isinstance(raw_alerts, list):
        return {"watchdog-stale"}

    events: set[str] = set()
    for item in raw_alerts:
        mapped = map_alert_to_event(item)
        if mapped and mapped in ALLOWED_EVENTS:
            events.add(mapped)
    return events


def load_state(state_path: str) -> set[str]:
    """Load the previously active event set from state JSON (empty if absent/invalid)."""
    p = Path(state_path)
    if not p.is_file() or p.is_symlink():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    raw = data.get("active_events", [])
    if not isinstance(raw, list):
        return set()
    return {e for e in raw if isinstance(e, str) and e in ALLOWED_EVENTS and e != "health-recovered"}


def save_state(state_path: str, active_events: set[str], now: dt.datetime | None = None) -> None:
    """Atomically write alert state JSON with mode 0600."""
    target = Path(state_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "active_events": sorted(e for e in active_events if e in ALLOWED_EVENTS and e != "health-recovered"),
        "updated_at": (now or utc_now()).isoformat(),
    }
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_path = tempfile.mkstemp(dir=str(target.parent), prefix=".alert-state.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, state_path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def run_alert(alert_bin: str, event: str) -> bool:
    """Invoke /usr/local/sbin/brina-alert <event> for an allowlisted event."""
    if event not in ALLOWED_EVENTS:
        raise ValueError(f"Refusing non-allowlisted event: {event!r}")
    try:
        proc = subprocess.run(
            [alert_bin, event],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def process_once(
    *,
    status_path: str,
    state_path: str,
    alert_bin: str,
    max_stale_seconds: int = DEFAULT_MAX_STALE_SECONDS,
    now: dt.datetime | None = None,
    dry_run: bool = False,
    sender: Callable[[str, str], bool] = run_alert,
) -> tuple[int, dict[str, object]]:
    """Evaluate status once, trigger transitions, and persist updated state."""
    current_time = now or utc_now()
    previous = load_state(state_path)
    current = evaluate_active_events(
        status_path,
        now=current_time,
        max_stale_seconds=max_stale_seconds,
    )

    to_fire = sorted(current - previous)
    send_recovered = bool(previous) and not current
    sent: list[str] = []
    failed: list[str] = []

    if dry_run:
        planned = to_fire + (["health-recovered"] if send_recovered else [])
        return 0, {
            "previous": sorted(previous),
            "current": sorted(current),
            "planned": planned,
            "sent": [],
            "failed": [],
        }

    # Retain previously notified events that remain active.
    next_state: set[str] = set(previous & current)

    for event in to_fire:
        if sender(alert_bin, event):
            sent.append(event)
            next_state.add(event)
        else:
            failed.append(event)

    if send_recovered:
        if sender(alert_bin, "health-recovered"):
            sent.append("health-recovered")
            next_state.clear()
        else:
            failed.append("health-recovered")
            # Keep previous active events so recovery retries on next tick.
            next_state = set(previous)

    save_state(state_path, next_state, now=current_time)

    exit_code = 0 if not failed else 1
    return exit_code, {
        "previous": sorted(previous),
        "current": sorted(current),
        "sent": sent,
        "failed": failed,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BRINA health -> Telegram alert bridge")
    parser.add_argument("--status", default=DEFAULT_STATUS_PATH, help="Input status.json path")
    parser.add_argument("--state", default=DEFAULT_STATE_PATH, help="Persistent alert state JSON path")
    parser.add_argument("--alert-bin", default=DEFAULT_ALERT_BIN, help="Path to brina-alert wrapper")
    parser.add_argument(
        "--max-stale-seconds",
        type=int,
        default=DEFAULT_MAX_STALE_SECONDS,
        help="Max allowed age of status.json before watchdog-stale (default: 900)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print planned transitions without sending or writing state")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.max_stale_seconds <= 0:
        sys.stderr.write("--max-stale-seconds must be positive.\n")
        return 2
    code, report = process_once(
        status_path=args.status,
        state_path=args.state,
        alert_bin=args.alert_bin,
        max_stale_seconds=args.max_stale_seconds,
        dry_run=args.dry_run,
    )
    if args.dry_run or report["sent"] or report["failed"]:
        sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
