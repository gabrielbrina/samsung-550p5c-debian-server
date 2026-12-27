#!/usr/bin/env python3
"""BRINA health & backup watchdog snapshot generator (Python stdlib only).

Publishes a sanitized JSON snapshot (schema=1, <=16 KiB) atomically to
/run/brina-health/public/status.json for both Glance (/app/assets/status.json)
and Passo 2 (brina-telegram-bot).
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MAX_JSON_BYTES = 16 * 1024
DEFAULT_OUTPUT = "/run/brina-health/public/status.json"
DEFAULT_CACHE = "/var/lib/brina-health/smart-cache.json"
DEFAULT_EXPECTED_UUID = "4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7"

RUN_ID_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|\d{8})-\d{6}$")
JOURNAL_COMPLETE_RE = re.compile(r"Backup complete and verified:\s*(\d{4}-\d{2}-\d{2}-\d{6})")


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


def read_cpu_temp_c() -> float | None:
    temps: list[float] = []
    for hwmon in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name_path = Path(hwmon) / "name"
        if not name_path.is_file():
            continue
        try:
            name = name_path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if name != "coretemp":
            continue
        for temp_input in sorted(glob.glob(f"{hwmon}/temp*_input")):
            try:
                raw = int(Path(temp_input).read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                continue
            temps.append(raw / 1000.0)
    return round(max(temps), 1) if temps else None


def read_disk_usage(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        return {
            "path": path,
            "mounted": False,
            "total_bytes": None,
            "free_bytes": None,
            "used_pct": None,
        }
    st = os.statvfs(path)
    total = st.f_frsize * st.f_blocks
    free = st.f_frsize * st.f_bavail
    used_pct = round(((total - (st.f_frsize * st.f_bfree)) / total) * 100.0, 1) if total > 0 else None
    return {
        "path": path,
        "mounted": True,
        "total_bytes": total,
        "free_bytes": free,
        "used_pct": used_pct,
    }


def check_hdd_uuid(mount_path: str, expected_uuid: str) -> tuple[bool, bool]:
    if os.path.islink(mount_path) or not os.path.isdir(mount_path):
        return False, False
    try:
        mp = subprocess.run(["mountpoint", "-q", "--", mount_path], check=False, timeout=5)
        if mp.returncode != 0:
            return False, False
        fm = subprocess.run(
            ["findmnt", "-n", "-o", "UUID", "--target", mount_path],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        actual = fm.stdout.strip()
        return True, (fm.returncode == 0 and actual == expected_uuid)
    except (OSError, subprocess.TimeoutExpired):
        return False, False


def _load_smart_cache(cache_path: str) -> dict[str, Any]:
    p = Path(cache_path)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_smart_cache(cache_path: str, cache: dict[str, Any]) -> None:
    p = Path(cache_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".smart-cache.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, cache_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_smart_status(
    device: str,
    cache_path: str,
    ttl_seconds: int,
    now: dt.datetime,
) -> str:
    if not device or not os.path.exists(device):
        return "UNKNOWN"

    cache = _load_smart_cache(cache_path)
    entry = cache.get(device) if isinstance(cache.get(device), dict) else None
    if entry:
        checked_at = parse_iso(entry.get("checked_at"))
        if checked_at and (now - checked_at).total_seconds() < ttl_seconds:
            return str(entry.get("status", "UNKNOWN"))

    try:
        proc = subprocess.run(
            ["smartctl", "-j", "-a", "-n", "standby,3,5", device],
            capture_output=True,
            text=True,
            check=False,
            timeout=25,
        )
    except (OSError, subprocess.TimeoutExpired):
        return str(entry.get("status", "UNKNOWN")) if entry else "UNKNOWN"

    # Bit 1 (exit code 2): device is in standby/low-power mode — keep cached reading.
    if proc.returncode == 2 and entry and entry.get("status"):
        return str(entry["status"])

    status = "UNKNOWN"
    try:
        payload = json.loads(proc.stdout)
        passed = payload.get("smart_status", {}).get("passed")
        if passed is True:
            status = "PASSED"
        elif passed is False:
            status = "FAILED"
    except ValueError:
        status = "UNKNOWN"

    cache[device] = {
        "checked_at": now.isoformat(),
        "status": status,
    }
    _save_smart_cache(cache_path, cache)
    return status


def check_brinabooks_backup(
    snapshots_dir: str,
    max_age_hours: float,
    now: dt.datetime,
) -> tuple[bool, str | None]:
    p = Path(snapshots_dir)
    if not p.is_dir():
        return False, None
    candidates = sorted(
        (d for d in p.iterdir() if d.is_dir() and RUN_ID_RE.match(d.name)),
        key=lambda d: d.name,
        reverse=True,
    )
    if not candidates:
        return False, None
    latest = candidates[0]
    try:
        mtime = dt.datetime.fromtimestamp(latest.stat().st_mtime, tz=dt.timezone.utc)
    except OSError:
        return False, latest.name
    age_hours = (now - mtime).total_seconds() / 3600.0
    return (age_hours <= max_age_hours), latest.name


def check_journal_completion(run_id: str) -> bool:
    try:
        proc = subprocess.run(
            ["journalctl", "-u", "samsung-backup.service", "-n", "120", "--no-pager", "-o", "cat"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if proc.returncode != 0:
            return False
        for line in proc.stdout.splitlines():
            m = JOURNAL_COMPLETE_RE.search(line)
            if m and m.group(1) == run_id:
                return True
        return False
    except (OSError, subprocess.TimeoutExpired):
        return False


def check_pcloud_backup(
    staging_root: str,
    max_age_hours: float,
    now: dt.datetime,
    journal_checker=check_journal_completion,
) -> dict[str, Any]:
    p = Path(staging_root)
    if not p.is_dir():
        return {
            "pcloud_run_id": None,
            "pcloud_verified": False,
            "pcloud_complete": False,
        }
    runs = sorted(
        (d for d in p.iterdir() if d.is_dir() and RUN_ID_RE.match(d.name)),
        key=lambda d: d.name,
        reverse=True,
    )
    if not runs:
        return {
            "pcloud_run_id": None,
            "pcloud_verified": False,
            "pcloud_complete": False,
        }
    latest = runs[0]
    sums_ok = (latest / "SHA256SUMS").is_file() and (latest / "SHA256SUMS").stat().st_size > 0
    verified_file = latest / ".verified"
    verified_ok = sums_ok and verified_file.is_file()
    if verified_ok:
        try:
            mtime = dt.datetime.fromtimestamp(verified_file.stat().st_mtime, tz=dt.timezone.utc)
            verified_ok = ((now - mtime).total_seconds() / 3600.0) <= max_age_hours
        except OSError:
            verified_ok = False
    complete_ok = verified_ok and bool(journal_checker(latest.name))
    return {
        "pcloud_run_id": latest.name,
        "pcloud_verified": verified_ok,
        "pcloud_complete": complete_ok,
    }


def evaluate_alerts(snapshot: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    alerts: list[str] = []

    cpu_c = snapshot.get("cpu_c")
    if isinstance(cpu_c, (int, float)):
        if cpu_c >= cfg["cpu_crit_c"]:
            alerts.append(f"cpu_critical:{cpu_c:.1f}C")
        elif cpu_c >= cfg["cpu_warn_c"]:
            alerts.append(f"cpu_warn:{cpu_c:.1f}C")

    for label in ("ssd", "hdd"):
        disk = snapshot.get(label) or {}
        if not disk.get("mounted", False):
            alerts.append(f"{label}_not_mounted")
            continue
        if label == "hdd" and not disk.get("uuid_ok", False):
            alerts.append("hdd_uuid_mismatch")
        used_pct = disk.get("used_pct")
        if isinstance(used_pct, (int, float)):
            if used_pct >= cfg["disk_crit_pct"]:
                alerts.append(f"{label}_disk_critical:{used_pct:.1f}%")
            elif used_pct >= cfg["disk_warn_pct"]:
                alerts.append(f"{label}_disk_warn:{used_pct:.1f}%")
        smart = str(disk.get("smart", "UNKNOWN")).upper()
        if smart == "FAILED":
            alerts.append(f"{label}_smart_failed")

    backup = snapshot.get("backup") or {}
    if not backup.get("brinabooks_ok", False):
        alerts.append("backup_brinabooks_failed_or_stale")
    if not backup.get("pcloud_verified", False):
        alerts.append("backup_pcloud_unverified")
    elif not backup.get("pcloud_complete", False):
        alerts.append("backup_pcloud_incomplete")

    return alerts


def normalize_snapshot(raw: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Sanitize and recompute alerts/healthy for live or fixture payloads."""
    ssd_raw = raw.get("ssd") if isinstance(raw.get("ssd"), dict) else {}
    hdd_raw = raw.get("hdd") if isinstance(raw.get("hdd"), dict) else {}
    backup_raw = raw.get("backup") if isinstance(raw.get("backup"), dict) else {}

    snapshot: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "generated_at": str(raw.get("generated_at") or utc_now().isoformat()),
        "healthy": False,
        "cpu_c": raw.get("cpu_c") if isinstance(raw.get("cpu_c"), (int, float)) else None,
        "ssd": {
            "path": str(ssd_raw.get("path", "/")),
            "mounted": bool(ssd_raw.get("mounted", False)),
            "total_bytes": ssd_raw.get("total_bytes"),
            "free_bytes": ssd_raw.get("free_bytes"),
            "used_pct": ssd_raw.get("used_pct"),
            "smart": str(ssd_raw.get("smart", "UNKNOWN")),
        },
        "hdd": {
            "path": str(hdd_raw.get("path", cfg["data_mount"])),
            "mounted": bool(hdd_raw.get("mounted", False)),
            "uuid_ok": bool(hdd_raw.get("uuid_ok", False)),
            "total_bytes": hdd_raw.get("total_bytes"),
            "free_bytes": hdd_raw.get("free_bytes"),
            "used_pct": hdd_raw.get("used_pct"),
            "smart": str(hdd_raw.get("smart", "UNKNOWN")),
        },
        "backup": {
            "brinabooks_ok": bool(backup_raw.get("brinabooks_ok", False)),
            "brinabooks_latest": backup_raw.get("brinabooks_latest"),
            "pcloud_run_id": backup_raw.get("pcloud_run_id"),
            "pcloud_verified": bool(backup_raw.get("pcloud_verified", False)),
            "pcloud_complete": bool(backup_raw.get("pcloud_complete", False)),
        },
        "alerts": [],
    }

    alerts = evaluate_alerts(snapshot, cfg)
    snapshot["alerts"] = alerts
    snapshot["healthy"] = len(alerts) == 0
    return snapshot


def serialize_snapshot(snapshot: dict[str, Any]) -> bytes:
    encoded = (json.dumps(snapshot, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError(f"status.json exceeds {MAX_JSON_BYTES} bytes ({len(encoded)})")
    return encoded


def write_atomic(output_path: str, payload: bytes) -> None:
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(target.parent), prefix=".status.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, output_path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def config_from_env() -> dict[str, Any]:
    return {
        "data_mount": os.environ.get("DATA_MOUNT", "/srv/dados"),
        "expected_hdd_uuid": os.environ.get("EXPECTED_HDD_UUID", DEFAULT_EXPECTED_UUID),
        "ssd_device": os.environ.get("SSD_DEVICE", ""),
        "hdd_device": os.environ.get("HDD_DEVICE", ""),
        "brinabooks_snapshots": os.environ.get(
            "BRINABOOKS_SNAPSHOTS", "/home/brina/.local/share/brinabooks/snapshots"
        ),
        "backup_staging_root": os.environ.get(
            "BACKUP_STAGING_ROOT", "/srv/dados/backups/staging"
        ),
        "cpu_warn_c": float(os.environ.get("CPU_WARN_C", "80")),
        "cpu_crit_c": float(os.environ.get("CPU_CRIT_C", "90")),
        "disk_warn_pct": float(os.environ.get("DISK_WARN_PCT", "85")),
        "disk_crit_pct": float(os.environ.get("DISK_CRIT_PCT", "95")),
        "smart_cache_ttl_seconds": int(os.environ.get("SMART_CACHE_TTL_SECONDS", "3600")),
        "brinabooks_max_age_hours": float(os.environ.get("BRINABOOKS_MAX_AGE_HOURS", "26")),
        "pcloud_max_age_hours": float(os.environ.get("PCLOUD_MAX_AGE_HOURS", "26")),
    }


def collect_live(cfg: dict[str, Any], cache_path: str, now: dt.datetime | None = None) -> dict[str, Any]:
    current = now or utc_now()
    ssd_usage = read_disk_usage("/")
    ssd_smart = read_smart_status(
        cfg["ssd_device"], cache_path, cfg["smart_cache_ttl_seconds"], current
    )
    hdd_mounted, hdd_uuid_ok = check_hdd_uuid(cfg["data_mount"], cfg["expected_hdd_uuid"])
    hdd_usage = read_disk_usage(cfg["data_mount"]) if hdd_mounted else {
        "path": cfg["data_mount"],
        "mounted": False,
        "total_bytes": None,
        "free_bytes": None,
        "used_pct": None,
    }
    hdd_smart = (
        read_smart_status(cfg["hdd_device"], cache_path, cfg["smart_cache_ttl_seconds"], current)
        if hdd_mounted
        else "UNKNOWN"
    )
    bb_ok, bb_latest = check_brinabooks_backup(
        cfg["brinabooks_snapshots"], cfg["brinabooks_max_age_hours"], current
    )
    pc = check_pcloud_backup(
        cfg["backup_staging_root"], cfg["pcloud_max_age_hours"], current
    )

    raw = {
        "schema": SCHEMA_VERSION,
        "generated_at": current.isoformat(),
        "cpu_c": read_cpu_temp_c(),
        "ssd": {**ssd_usage, "smart": ssd_smart},
        "hdd": {**hdd_usage, "uuid_ok": hdd_uuid_ok, "smart": hdd_smart},
        "backup": {
            "brinabooks_ok": bb_ok,
            "brinabooks_latest": bb_latest,
            **pc,
        },
    }
    return normalize_snapshot(raw, cfg)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BRINA health watchdog snapshot generator")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Output status.json path")
    parser.add_argument("--cache", default=DEFAULT_CACHE, help="SMART cache JSON path")
    parser.add_argument("--fixture", default=None, help="Load raw snapshot from fixture JSON")
    parser.add_argument("--dry-run", action="store_true", help="Print JSON instead of writing")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = config_from_env()

    if args.fixture:
        raw = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
        snapshot = normalize_snapshot(raw, cfg)
    else:
        snapshot = collect_live(cfg, args.cache)

    payload = serialize_snapshot(snapshot)
    if args.dry_run:
        sys.stdout.buffer.write(payload)
    else:
        write_atomic(args.output, payload)

    return 0 if snapshot["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
