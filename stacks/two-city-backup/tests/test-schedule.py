#!/usr/bin/env python3
"""Validate all two-city systemd timer schedules against blackout and overlap rules."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

STACK_DIR = Path(__file__).resolve().parent.parent
TIMERS = {
    ("samsung", "backup"): (STACK_DIR / "systemd/samsung/two-city-backup.timer", 8, 0, None),
    ("samsung", "verify"): (STACK_DIR / "systemd/samsung/two-city-verify.timer", 12, 0, "Sun"),
    ("samsung", "retain"): (STACK_DIR / "systemd/samsung/two-city-retain.timer", 16, 0, "Sun"),
    ("surface", "backup"): (STACK_DIR / "systemd/surface/two-city-backup.timer", 10, 0, None),
    ("surface", "verify"): (STACK_DIR / "systemd/surface/two-city-verify.timer", 14, 0, "Sun"),
    ("surface", "retain"): (STACK_DIR / "systemd/surface/two-city-retain.timer", 18, 0, "Sun"),
}

BLACKOUT_WINDOWS_MIN = [
    (4 * 60 + 35, "brinabooks-backup.timer"),
    (5 * 60 + 0, "samsung-backup.timer"),
]


def parse_oncalendar(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("OnCalendar="):
            return line.split("=", 1)[1].strip()
    raise AssertionError(f"No OnCalendar= found in {path}")


def main() -> None:
    passed = 0
    failed = 0
    seen_slots: set[tuple[str | None, int, int]] = set()
    sa = shutil.which("systemd-analyze")

    for (role, job), (path, exp_h, exp_m, exp_dow) in TIMERS.items():
        if not path.is_file():
            print(f"FAIL: missing timer file {path}", file=sys.stderr)
            failed += 1
            continue

        text = path.read_text(encoding="utf-8")
        cal = parse_oncalendar(path)

        # Verify expected timezone & directives
        for req in ("America/Sao_Paulo", "RandomizedDelaySec=5min", "AccuracySec=1min", "Persistent=true"):
            if req not in text:
                print(f"FAIL: {path.name} ({role}) missing '{req}'", file=sys.stderr)
                failed += 1
            else:
                passed += 1

        # Parse time and optional day-of-week
        m = re.fullmatch(r"(?:(Sun)\s+)?\*-\*-\*\s+(\d{2}):(\d{2}):00\s+America/Sao_Paulo", cal)
        if not m:
            print(f"FAIL: unexpected OnCalendar format in {path}: {cal}", file=sys.stderr)
            failed += 1
            continue
        dow, h, mi = m.group(1), int(m.group(2)), int(m.group(3))
        if (dow, h, mi) != (exp_dow, exp_h, exp_m):
            print(f"FAIL: {role}/{job} expected {(exp_dow, exp_h, exp_m)}, got {(dow, h, mi)}", file=sys.stderr)
            failed += 1
        else:
            passed += 1

        # Check blackout window (+/- 90 minutes around 04:35 and 05:00)
        slot_min = h * 60 + mi
        for b_min, b_name in BLACKOUT_WINDOWS_MIN:
            if abs(slot_min - b_min) < 90:
                print(f"FAIL: {role}/{job} violates blackout around {b_name}", file=sys.stderr)
                failed += 1
            else:
                passed += 1

        # Ensure zero overlap across hosts/jobs
        slot_key = (dow, h, mi)
        if slot_key in seen_slots:
            print(f"FAIL: duplicate schedule slot {slot_key} for {role}/{job}", file=sys.stderr)
            failed += 1
        else:
            seen_slots.add(slot_key)
            passed += 1

        # Validate expression via systemd-analyze calendar when installed
        if sa:
            res = subprocess.run([sa, "calendar", cal], capture_output=True, text=True)
            if res.returncode != 0:
                print(f"FAIL: systemd-analyze calendar rejected '{cal}': {res.stderr.strip()}", file=sys.stderr)
                failed += 1
            else:
                passed += 1

    print(f"Summary: {passed} passed, {failed} failed")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
