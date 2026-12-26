#!/usr/bin/env python3
"""Stage essential Surface Pro 4 files for two-city encrypted restic backup.

Invariants:
- Reads only from an explicit absolute-path allowlist.
- Rejects symlinks, CHANGE_ME placeholders, and forbidden offsite/cache paths.
- Uses sqlite3 hot backup API for any *.db / *.sqlite / *.sqlite3 files found.
- Writes metadata.json and SHA256SUMS manifest.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

FORBIDDEN_PREFIXES = (
    "/srv/offsite",
    "/srv/dados/offsite",
    "/srv/dados/backups",
    "/srv/two-city-jail",
    "/var/cache/two-city",
    "/var/lib/two-city",
    "/root/.cache/restic",
)


def fail(msg: str) -> None:
    print(f"[stage-surface] ERROR: {msg}", file=sys.stderr)
    raise SystemExit(1)


def is_forbidden_path(p: Path) -> bool:
    s = str(p.resolve(strict=False))
    for prefix in FORBIDDEN_PREFIXES:
        if s == prefix or s.startswith(prefix + "/"):
            return True
    return False


def assert_no_symlink_components(path: Path) -> None:
    cur = Path("/")
    for part in path.parts:
        if part in ("", "/"):
            continue
        cur = cur / part
        if cur.is_symlink():
            fail(f"Refusing symlink component: {cur}")


def sqlite_hot_backup(src: Path, dst: Path, deadline_s: int) -> None:
    deadline = time.monotonic() + deadline_s

    def check_deadline(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError(f"SQLite backup exceeded {deadline_s}s for {src.name}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    uri = src.resolve(strict=True).as_uri() + "?mode=ro"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10)) as sconn, \
             contextlib.closing(sqlite3.connect(str(dst))) as dconn:
            sconn.backup(dconn, pages=100, progress=check_deadline, sleep=0.25)
            check = dconn.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                fail(f"SQLite quick_check failed for {src.name}: {check}")
    except sqlite3.Error as exc:
        fail(f"SQLite error while processing {src.name}: {exc}")


def copy_file_safe(src: Path, dst: Path, deadline_s: int) -> None:
    if src.is_symlink() or not src.is_file():
        fail(f"Source is not a regular non-symlink file: {src}")
    if is_forbidden_path(src):
        fail(f"Source overlaps forbidden path: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
        sqlite_hot_backup(src, dst, deadline_s)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def copy_tree_no_symlinks(src: Path, dst: Path, deadline_s: int) -> int:
    if is_forbidden_path(src):
        fail(f"Source overlaps forbidden path: {src}")
    copied = 0
    for root, dirs, files in os.walk(src, followlinks=False):
        root_p = Path(root)
        for d in list(dirs):
            if (root_p / d).is_symlink():
                fail(f"Unexpected symlink directory: {root_p / d}")
        for f in files:
            fp = root_p / f
            if fp.is_symlink():
                fail(f"Unexpected symlink file: {fp}")
            if is_forbidden_path(fp):
                fail(f"File overlaps forbidden path: {fp}")
            rel = fp.relative_to(src)
            copy_file_safe(fp, dst / rel, deadline_s)
            copied += 1
    return copied


def write_sha256_manifest(root: Path) -> int:
    entries: list[str] = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            fail(f"Unexpected symlink in staged tree: {p}")
        if not p.is_file() or p.name == "SHA256SUMS":
            continue
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        rel = p.relative_to(root).as_posix()
        entries.append(f"{h.hexdigest()}  {rel}")
    if not entries:
        fail("Staged tree is empty; refusing to write empty SHA256SUMS")
    manifest = root / "SHA256SUMS"
    manifest.write_text("\n".join(entries) + "\n", encoding="utf-8")
    os.chmod(manifest, 0o600)
    return len(entries)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Stage Surface Pro 4 essential files for two-city restic backup.")
    ap.add_argument("--dest", required=True, help="Destination staging directory")
    ap.add_argument("--files-list", required=True, help="Allowlist file with absolute paths")
    ap.add_argument("--sqlite-deadline", type=int, default=int(os.environ.get("SQLITE_DEADLINE_SECONDS", "120")))
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    dest = Path(args.dest)
    files_list = Path(args.files_list)
    assert_no_symlink_components(dest)
    assert_no_symlink_components(files_list)
    if is_forbidden_path(dest):
        fail(f"Destination overlaps forbidden path: {dest}")
    if not files_list.is_file():
        fail(f"Allowlist file missing: {files_list}")

    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)

    copied = 0
    for raw in files_list.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "CHANGE_ME" in line:
            fail(f"Unresolved placeholder in allowlist: {line}")
        p = Path(line)
        if not p.is_absolute():
            fail(f"Allowlist path must be absolute: {line}")
        if is_forbidden_path(p):
            fail(f"Allowlist path overlaps forbidden path: {line}")
        assert_no_symlink_components(p)
        if not p.exists():
            continue
        target = dest / "surface" / p.relative_to("/")
        if p.is_file():
            copy_file_safe(p, target, args.sqlite_deadline)
            copied += 1
        elif p.is_dir():
            copied += copy_tree_no_symlinks(p, target, args.sqlite_deadline)

    if copied == 0:
        fail("No files were staged from allowlist")

    meta = {
        "role": "surface",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "file_count": copied,
    }
    meta_path = dest / "metadata.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    os.chmod(meta_path, 0o600)

    total = write_sha256_manifest(dest)
    print(f"[stage-surface] OK: staged {total} files")


if __name__ == "__main__":
    main()
