#!/usr/bin/env python3
"""Verify a restored two-city backup sample directory.

Checks:
- SHA256SUMS exists, is non-empty, contains safe relative paths only, and every checksum matches.
- Rejects any symlinks in the restored sample.
- Runs SQLite `PRAGMA quick_check` on restored *.db / *.sqlite / *.sqlite3 files.
- For role=samsung: requires brinabooks/catalog.sqlite3 (`books` table),
  brinabooks/queue.sqlite3, brinabooks/bookorbit.dump (non-empty + pg_restore --list if available),
  brinabooks/.env, brinabooks/login.sha256, >=1 Jellyfin DB, and qBittorrent BT_backup entry.
- For role=surface: requires metadata.json and >=1 restored file under surface/.
- Optionally writes JSON verification status file (used to gate Sunday forget/prune).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def fail(msg: str, status_file: Path | None = None, role: str = "") -> None:
    print(f"[verify-restore] ERROR: {msg}", file=sys.stderr)
    if status_file is not None:
        status_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ok": False,
            "role": role,
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "error": msg,
        }
        status_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(status_file, 0o600)
    raise SystemExit(1)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_sqlite(path: Path, required_table: str = "") -> None:
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
            res = conn.execute("PRAGMA quick_check").fetchone()[0]
            if res != "ok":
                raise RuntimeError(f"PRAGMA quick_check returned '{res}'")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if not tables:
                raise RuntimeError("database has zero tables")
            if required_table and required_table not in tables:
                raise RuntimeError(f"missing required table '{required_table}'")
    except Exception as exc:
        raise RuntimeError(f"SQLite verification failed for {path.name}: {exc}") from exc


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Verify a restored two-city backup sample.")
    ap.add_argument("--root", required=True, help="Restored sample directory")
    ap.add_argument("--role", required=True, choices=("samsung", "surface"), help="Backup role")
    ap.add_argument("--status-file", default="", help="Optional JSON status output path")
    ap.add_argument("--snapshot-id", default="", help="Optional snapshot ID for status record")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    root = Path(args.root)
    status_file = Path(args.status_file) if args.status_file else None

    if not root.is_dir() or root.is_symlink():
        fail(f"Restore root missing or symlink: {root}", status_file, args.role)

    # Reject any symlinks inside restored tree
    for p in root.rglob("*"):
        if p.is_symlink():
            fail(f"Unexpected symlink inside restored tree: {p}", status_file, args.role)

    manifest = root / "SHA256SUMS"
    if not manifest.is_file() or manifest.stat().st_size == 0:
        fail("SHA256SUMS missing or empty in restored sample", status_file, args.role)

    checked = 0
    for lineno, raw in enumerate(manifest.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2:
            fail(f"Malformed SHA256SUMS line {lineno}", status_file, args.role)
        expected_hash, rel = parts
        rel_p = Path(rel)
        if rel_p.is_absolute() or ".." in rel_p.parts:
            fail(f"Unsafe path in SHA256SUMS line {lineno}: {rel}", status_file, args.role)
        target = root / rel_p
        if not target.is_file():
            fail(f"Missing restored file listed in SHA256SUMS: {rel}", status_file, args.role)
        actual_hash = sha256_file(target)
        if actual_hash != expected_hash:
            fail(f"SHA-256 mismatch for {rel}", status_file, args.role)
        checked += 1

    if checked == 0:
        fail("SHA256SUMS listed zero files", status_file, args.role)

    meta_path = root / "metadata.json"
    if not meta_path.is_file():
        fail("metadata.json missing from restored sample", status_file, args.role)

    if args.role == "samsung":
        for req in (
            "brinabooks/catalog.sqlite3",
            "brinabooks/queue.sqlite3",
            "brinabooks/.env",
            "brinabooks/login.sha256",
            "brinabooks/bookorbit.dump",
        ):
            rp = root / req
            if not rp.is_file() or rp.stat().st_size == 0:
                fail(f"Required Samsung sample file missing or empty: {req}", status_file, args.role)
        try:
            check_sqlite(root / "brinabooks/catalog.sqlite3", "books")
            check_sqlite(root / "brinabooks/queue.sqlite3")
        except RuntimeError as exc:
            fail(str(exc), status_file, args.role)

        pg_restore = shutil.which("pg_restore")
        if pg_restore:
            res = subprocess.run(
                [pg_restore, "--list", str(root / "brinabooks/bookorbit.dump")],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                fail("Restored bookorbit.dump failed pg_restore --list", status_file, args.role)

        jf_dbs = sorted((root / "jellyfin/db").glob("*.db")) if (root / "jellyfin/db").is_dir() else []
        if not jf_dbs:
            fail("No restored Jellyfin *.db files found", status_file, args.role)
        for db in jf_dbs:
            try:
                check_sqlite(db)
            except RuntimeError as exc:
                fail(str(exc), status_file, args.role)

        bt_dir = root / "qbittorrent/BT_backup"
        if not bt_dir.is_dir() or not any(p.suffix in (".torrent", ".fastresume") for p in bt_dir.rglob("*") if p.is_file()):
            fail("Restored qBittorrent BT_backup missing .torrent/.fastresume files", status_file, args.role)
    else:
        surf_dir = root / "surface"
        if not surf_dir.is_dir() or not any(p.is_file() for p in surf_dir.rglob("*")):
            fail("No restored files found under surface/", status_file, args.role)
        for db in surf_dir.rglob("*"):
            if db.is_file() and db.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                try:
                    check_sqlite(db)
                except RuntimeError as exc:
                    fail(str(exc), status_file, args.role)

    if status_file is not None:
        status_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ok": True,
            "role": args.role,
            "snapshot_id": args.snapshot_id,
            "verified_files": checked,
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        status_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(status_file, 0o600)

    print(f"[verify-restore] OK: verified {checked} files for role={args.role}")


if __name__ == "__main__":
    main()
