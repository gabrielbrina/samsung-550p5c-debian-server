#!/usr/bin/env python3
"""Bounded backup helper for Personal Utilities (Homebox SQLite + ChangeDetection JSON allowlist).

Enforces:
  - Homebox SQLite hot backup via read-only URI, quick_check, deadline, max 32 MiB.
  - ChangeDetection positive allowlist ONLY:
      changedetection.json
      <uuid>/watch.json
      <uuid>/tag.json
    Rejects symlinks, invalid UUIDs, non-JSON files, and enforces max 4 MiB total.
  - Explicitly excludes homebox/data/blobs/**, WAL/SHM, ChangeDetection history*/.br/.png/.gz,
    and BRINA Sunday Edition outputs.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Sequence

MAX_HOMEBOX_DB_BYTES = 32 * 1024 * 1024  # 32 MiB
MAX_CD_JSON_TOTAL_BYTES = 4 * 1024 * 1024  # 4 MiB
ALLOWED_UUID_FILES = frozenset({"watch.json", "tag.json"})


def _is_valid_uuid(name: str) -> bool:
    try:
        parsed = uuid.UUID(name)
    except ValueError:
        return False
    return str(parsed) == name.lower()


def backup_homebox_db(
    src_db: Path,
    dst_db: Path,
    *,
    max_bytes: int = MAX_HOMEBOX_DB_BYTES,
    deadline_seconds: int = 60,
) -> dict[str, object]:
    """Take a hot SQLite backup of homebox.db within a size cap and deadline."""
    if not src_db.exists():
        raise FileNotFoundError(f"Homebox database not found: {src_db}")
    if src_db.is_symlink() or not src_db.is_file():
        raise ValueError(f"Homebox database must be a regular non-symlink file: {src_db}")

    src_size = src_db.stat().st_size
    if src_size == 0:
        raise ValueError(f"Homebox database is empty: {src_db}")
    if src_size > max_bytes:
        raise ValueError(
            f"Homebox database exceeds {max_bytes} byte cap ({src_size} bytes): {src_db}"
        )

    dst_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst_db.with_suffix(dst_db.suffix + ".tmp")
    if tmp_dst.exists():
        tmp_dst.unlink()

    deadline = time.monotonic() + deadline_seconds

    def _progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError(f"Homebox SQLite backup exceeded {deadline_seconds}s deadline")

    uri = src_db.resolve(strict=True).as_uri() + "?mode=ro"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10)) as src, \
             contextlib.closing(sqlite3.connect(tmp_dst)) as dst:
            src.backup(dst, pages=100, progress=_progress, sleep=0.1)
            check = dst.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"SQLite quick_check failed for {src_db.name}: {check}")
            tables = {
                r[0]
                for r in dst.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if not tables:
                raise RuntimeError(f"SQLite backup has no tables: {src_db.name}")

        out_size = tmp_dst.stat().st_size
        if out_size == 0 or out_size > max_bytes:
            raise ValueError(
                f"Homebox backup size out of bounds ({out_size} bytes, cap {max_bytes})"
            )
        os.chmod(tmp_dst, 0o600)
        os.replace(tmp_dst, dst_db)
    except Exception:
        tmp_dst.unlink(missing_ok=True)
        raise

    return {"dst": str(dst_db), "bytes": out_size, "tables": len(tables)}


def _read_and_validate_json(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Refusing non-regular or symlink file: {path}")
    raw = path.read_bytes()
    json.loads(raw.decode("utf-8"))
    return raw


def stage_changedetection_allowlist(
    src_dir: Path,
    dst_dir: Path,
    *,
    max_total_bytes: int = MAX_CD_JSON_TOTAL_BYTES,
    retries: int = 3,
) -> dict[str, object]:
    """Copy ONLY validated ChangeDetection JSON allowlist files within max_total_bytes.

    Allowed:
      - changedetection.json
      - <valid-uuid>/watch.json
      - <valid-uuid>/tag.json
    """
    if not src_dir.exists() or src_dir.is_symlink() or not src_dir.is_dir():
        raise ValueError(f"ChangeDetection datastore must be a real non-symlink dir: {src_dir}")

    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            collected: list[tuple[Path, bytes]] = []
            total_bytes = 0

            root_cfg = src_dir / "changedetection.json"
            if root_cfg.exists() or root_cfg.is_symlink():
                raw = _read_and_validate_json(root_cfg)
                total_bytes += len(raw)
                if total_bytes > max_total_bytes:
                    raise ValueError(
                        f"ChangeDetection JSON allowlist exceeds {max_total_bytes} byte cap"
                    )
                collected.append((Path("changedetection.json"), raw))

            for entry in sorted(src_dir.iterdir(), key=lambda p: p.name):
                if entry.is_symlink():
                    # Ignore symlinks outside the allowlist, except fail if a UUID dir is symlinked.
                    if _is_valid_uuid(entry.name):
                        raise ValueError(f"Symlinked UUID directory rejected: {entry}")
                    continue
                if not entry.is_dir() or not _is_valid_uuid(entry.name):
                    continue
                for fname in sorted(ALLOWED_UUID_FILES):
                    candidate = entry / fname
                    if not (candidate.exists() or candidate.is_symlink()):
                        continue
                    raw = _read_and_validate_json(candidate)
                    total_bytes += len(raw)
                    if total_bytes > max_total_bytes:
                        raise ValueError(
                            f"ChangeDetection JSON allowlist exceeds {max_total_bytes} byte cap"
                        )
                    collected.append((Path(entry.name) / fname, raw))

            if not collected:
                raise ValueError(f"No allowlisted ChangeDetection JSON files found in {src_dir}")

            # Replace destination cleanly inside the staging directory.
            if dst_dir.exists():
                shutil.rmtree(dst_dir)
            dst_dir.mkdir(parents=True, exist_ok=True)
            for rel, raw in collected:
                target = dst_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                os.chmod(target, 0o600)

            return {
                "dst": str(dst_dir),
                "files": len(collected),
                "bytes": total_bytes,
                "attempts": attempt,
            }
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(0.2 * attempt)
                continue
            raise RuntimeError(
                f"Failed to stage ChangeDetection allowlist after {retries} attempts: {exc}"
            ) from exc

    raise RuntimeError(f"Failed to stage ChangeDetection allowlist: {last_error}")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bounded backup helper for Personal Utilities.")
    parser.add_argument(
        "--homebox-db",
        type=Path,
        default=Path("/srv/local/homebox/data/homebox.db"),
    )
    parser.add_argument(
        "--changedetection-dir",
        type=Path,
        default=Path("/srv/local/changedetection/datastore"),
    )
    parser.add_argument("--staging-dir", type=Path, required=True)
    parser.add_argument("--deadline-seconds", type=int, default=60)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        hb = backup_homebox_db(
            args.homebox_db,
            args.staging_dir / "homebox" / "homebox.db",
            deadline_seconds=args.deadline_seconds,
        )
        cd = stage_changedetection_allowlist(
            args.changedetection_dir,
            args.staging_dir / "changedetection",
        )
    except Exception as exc:
        print(f"[backup-utilities] ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"homebox": hb, "changedetection": cd}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
