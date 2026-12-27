#!/usr/bin/env python3
"""Stage essential Samsung 550P5C data for two-city encrypted restic backup.

Invariants:
- Never follows symlinks.
- Never stops/restarts qBittorrent or spawns a second client (MyAnonamouse 1-client rule).
- Validates BrinaBooks snapshot freshness (<= MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS),
  SQLite quick_check + schema, AI_ENCRYPTION_KEY presence (without printing it),
  and mandatory BookOrbit dump (pg_restore --list when pg_restore is available).
- Hot-backups Jellyfin SQLite databases using Python sqlite3 backup API.
- Writes SHA256SUMS manifest and metadata.json into the staging directory.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

FORBIDDEN_PREFIXES = (
    "/srv/dados/offsite",
    "/srv/dados/backups",
    "/srv/offsite",
    "/srv/two-city-jail",
    "/var/cache/two-city",
    "/var/lib/two-city",
    "/root/.cache/restic",
)


def fail(msg: str) -> None:
    print(f"[stage-samsung] ERROR: {msg}", file=sys.stderr)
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


def sqlite_hot_backup(src: Path, dst: Path, deadline_s: int, required_table: str = "") -> None:
    if not src.is_file() or src.is_symlink():
        fail(f"SQLite source is not a regular non-symlink file: {src}")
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
            if dst.stat().st_size == 0:
                fail(f"SQLite backup is empty for {src.name}")
            tables = {r[0] for r in dconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if not tables:
                fail(f"SQLite backup has zero tables: {src.name}")
            if required_table and required_table not in tables:
                fail(f"SQLite backup {src.name} missing required table '{required_table}'")
    except sqlite3.Error as exc:
        fail(f"SQLite error while processing {src.name}: {exc}")


def copy_tree_no_symlinks(src: Path, dst: Path) -> int:
    if not src.exists() or src.is_symlink():
        fail(f"Source directory missing or symlink: {src}")
    if is_forbidden_path(src):
        fail(f"Refusing forbidden source path: {src}")
    count = 0
    for root, dirs, files in os.walk(src, followlinks=False):
        root_p = Path(root)
        rel = root_p.relative_to(src)
        out_dir = dst / rel
        out_dir.mkdir(parents=True, exist_ok=True)
        for d in list(dirs):
            dp = root_p / d
            if dp.is_symlink():
                fail(f"Unexpected symlink directory in source: {dp}")
        for f in files:
            fp = root_p / f
            if fp.is_symlink():
                fail(f"Unexpected symlink file in source: {fp}")
            shutil.copy2(fp, out_dir / f, follow_symlinks=False)
            count += 1
    return count


def copy_allowlist(files_list: Path, dst_root: Path) -> int:
    if not files_list.is_file() or files_list.is_symlink():
        fail(f"Allowlist file missing or symlink: {files_list}")
    copied = 0
    for raw in files_list.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "CHANGE_ME" in line:
            fail(f"Unresolved placeholder in allowlist: {line}")
        p = Path(line)
        if not p.is_absolute():
            fail(f"Allowlist entry must be absolute: {line}")
        if is_forbidden_path(p):
            fail(f"Allowlist entry overlaps forbidden path: {line}")
        if not p.exists():
            continue
        assert_no_symlink_components(p)
        rel = p.relative_to("/")
        target = dst_root / rel
        if p.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target, follow_symlinks=False)
            copied += 1
        elif p.is_dir():
            copied += copy_tree_no_symlinks(p, target)
    return copied


def find_latest_brinabooks(snap_root: Path, max_age_hours: int) -> Path:
    if not snap_root.is_dir() or snap_root.is_symlink():
        fail(f"BrinaBooks snapshots directory missing or symlink: {snap_root}")
    dirs = sorted(
        d for d in snap_root.iterdir()
        if re.fullmatch(r"[0-9]{8}-[0-9]{6}", d.name) and d.is_dir() and not d.is_symlink()
    )
    if not dirs:
        fail(f"No BrinaBooks YYYYMMDD-HHMMSS snapshot found in {snap_root}")
    latest = dirs[-1]
    snap_dt = datetime.strptime(latest.name, "%Y%m%d-%H%M%S").astimezone()
    age_h = (datetime.now(timezone.utc) - snap_dt.astimezone(timezone.utc)).total_seconds() / 3600.0
    if age_h < -1.0:
        fail(f"Latest BrinaBooks snapshot '{latest.name}' is in the future ({age_h:.1f}h)")
    if age_h > max_age_hours:
        fail(f"Latest BrinaBooks snapshot '{latest.name}' is stale ({age_h:.1f}h > {max_age_hours}h)")
    return latest


def validate_brinabooks_env(env_path: Path) -> None:
    lines = env_path.read_text(encoding="utf-8", errors="strict").splitlines()
    matches = [ln for ln in lines if ln.startswith("AI_ENCRYPTION_KEY=")]
    if len(matches) != 1:
        fail(f"Expected exactly 1 AI_ENCRYPTION_KEY entry in .env, found {len(matches)}")
    value = matches[0].split("=", 1)[1].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        fail("AI_ENCRYPTION_KEY in .env is not a valid 64-character hex key")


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


def _is_valid_uuid(name: str) -> bool:
    try:
        parsed = uuid.UUID(name)
    except ValueError:
        return False
    return str(parsed) == name.lower()


def stage_sqlite_dir(src_dir: Path, dst_dir: Path, deadline_s: int, label: str) -> int:
    """Fail-safe hot backup of top-level SQLite DBs in src_dir (skips if src_dir absent)."""
    if not src_dir.exists():
        return 0
    if src_dir.is_symlink() or not src_dir.is_dir():
        fail(f"{label} data dir is not a real non-symlink directory: {src_dir}")
    assert_no_symlink_components(src_dir)
    if is_forbidden_path(src_dir):
        fail(f"Refusing forbidden {label} source path: {src_dir}")
    count = 0
    for candidate in sorted(src_dir.iterdir(), key=lambda p: p.name):
        if candidate.is_symlink():
            continue
        if candidate.is_file() and candidate.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            sqlite_hot_backup(candidate, dst_dir / candidate.name, deadline_s)
            count += 1
    return count


def stage_silverbullet_notes(src_dir: Path, dst_dir: Path) -> int:
    """Fail-safe copy of *.md notes from SilverBullet space (skips if src_dir absent)."""
    if not src_dir.exists():
        return 0
    if src_dir.is_symlink() or not src_dir.is_dir():
        fail(f"SilverBullet space dir is not a real non-symlink directory: {src_dir}")
    assert_no_symlink_components(src_dir)
    if is_forbidden_path(src_dir):
        fail(f"Refusing forbidden SilverBullet source path: {src_dir}")
    count = 0
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        root_p = Path(root)
        # Skip hidden directories (e.g. .git, .silverbullet caches)
        dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and not (root_p / d).is_symlink()]
        for f in sorted(files):
            if not f.lower().endswith(".md"):
                continue
            fp = root_p / f
            if fp.is_symlink() or not fp.is_file():
                continue
            rel = fp.relative_to(src_dir)
            target = dst_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, target, follow_symlinks=False)
            count += 1
    return count


def stage_homebox(src_dir: Path, dst_dir: Path, deadline_s: int) -> dict[str, int]:
    """Fail-safe staging of Homebox SQLite DB + data/blobs/ (skips if src_dir absent)."""
    if not src_dir.exists():
        return {"dbs": 0, "blobs": 0}
    if src_dir.is_symlink() or not src_dir.is_dir():
        fail(f"Homebox data dir is not a real non-symlink directory: {src_dir}")
    assert_no_symlink_components(src_dir)
    if is_forbidden_path(src_dir):
        fail(f"Refusing forbidden Homebox source path: {src_dir}")
    db_count = stage_sqlite_dir(src_dir, dst_dir, deadline_s, "Homebox")
    blob_count = 0
    blobs_dir = src_dir / "blobs"
    if blobs_dir.exists():
        if blobs_dir.is_symlink() or not blobs_dir.is_dir():
            fail(f"Homebox blobs dir is not a real non-symlink directory: {blobs_dir}")
        blob_count = copy_tree_no_symlinks(blobs_dir, dst_dir / "blobs")
    return {"dbs": db_count, "blobs": blob_count}


def stage_changedetection_allowlist(src_dir: Path, dst_dir: Path) -> int:
    """Fail-safe positive allowlist copy for ChangeDetection JSON config/watches."""
    if not src_dir.exists():
        return 0
    if src_dir.is_symlink() or not src_dir.is_dir():
        fail(f"ChangeDetection datastore is not a real non-symlink directory: {src_dir}")
    assert_no_symlink_components(src_dir)
    if is_forbidden_path(src_dir):
        fail(f"Refusing forbidden ChangeDetection source path: {src_dir}")

    allowed_uuid_files = ("watch.json", "tag.json")
    collected: list[tuple[Path, bytes]] = []

    def read_validated_json(path: Path) -> bytes:
        if path.is_symlink() or not path.is_file():
            fail(f"Refusing non-regular or symlink ChangeDetection file: {path}")
        raw = path.read_bytes()
        try:
            json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            fail(f"Invalid JSON in ChangeDetection file {path}: {exc}")
        return raw

    root_cfg = src_dir / "changedetection.json"
    if root_cfg.exists() or root_cfg.is_symlink():
        collected.append((Path("changedetection.json"), read_validated_json(root_cfg)))

    for entry in sorted(src_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink():
            if _is_valid_uuid(entry.name):
                fail(f"Refusing symlinked ChangeDetection UUID dir: {entry}")
            continue
        if not entry.is_dir() or not _is_valid_uuid(entry.name):
            continue
        for fname in allowed_uuid_files:
            cand = entry / fname
            if not (cand.exists() or cand.is_symlink()):
                continue
            collected.append((Path(entry.name) / fname, read_validated_json(cand)))

    for rel, raw in collected:
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        os.chmod(target, 0o600)
    return len(collected)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Stage Samsung essential files for two-city restic backup.")
    ap.add_argument("--dest", required=True, help="Empty destination staging directory (must not be symlink)")
    ap.add_argument("--brinabooks-snapshots", default=os.environ.get("BRINABOOKS_SNAPSHOTS", "/home/brina/.local/share/brinabooks/snapshots"))
    ap.add_argument("--max-brinabooks-age-hours", type=int, default=int(os.environ.get("MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS", "36")))
    ap.add_argument("--jellyfin-data", default=os.environ.get("JELLYFIN_DATA_DIR", "/var/lib/jellyfin/data"))
    ap.add_argument("--jellyfin-etc", default=os.environ.get("JELLYFIN_ETC_DIR", "/etc/jellyfin"))
    ap.add_argument("--qbt-config", default=os.environ.get("QBT_CONFIG_DIR", "/home/qbittorrent/.config/qBittorrent"))
    ap.add_argument("--qbt-bt-backup", default=os.environ.get("QBT_BT_BACKUP_DIR", "/home/qbittorrent/.local/share/qBittorrent/BT_backup"))
    ap.add_argument("--readeck-data", default=os.environ.get("READECK_DATA_DIR", "/srv/local/readeck/data"))
    ap.add_argument("--silverbullet-space", default=os.environ.get("SILVERBULLET_SPACE_DIR", "/srv/local/silverbullet/space"))
    ap.add_argument("--ezbookkeeping-data", default=os.environ.get("EZBOOKKEEPING_DATA_DIR", "/srv/local/ezbookkeeping/data"))
    ap.add_argument("--homebox-data", default=os.environ.get("HOMEBOX_DATA_DIR", "/srv/local/homebox/data"))
    ap.add_argument("--changedetection-dir", default=os.environ.get("CHANGEDETECTION_DATA_DIR", "/srv/local/changedetection/datastore"))
    ap.add_argument("--files-list", default=os.environ.get("TWO_CITY_FILES_LIST", ""))
    ap.add_argument("--sqlite-deadline", type=int, default=int(os.environ.get("SQLITE_DEADLINE_SECONDS", "120")))
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    dest = Path(args.dest)
    assert_no_symlink_components(dest)
    if is_forbidden_path(dest):
        fail(f"Destination overlaps forbidden path: {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)

    # 1. BrinaBooks + BookOrbit
    latest_bb = find_latest_brinabooks(Path(args.brinabooks_snapshots), args.max_brinabooks_age_hours)
    bb_dst = dest / "brinabooks"
    copy_tree_no_symlinks(latest_bb, bb_dst)
    for req in ("catalog.sqlite3", "queue.sqlite3", ".env", "login.sha256", "bookorbit.dump"):
        rf = bb_dst / req
        if not rf.is_file() or rf.is_symlink() or rf.stat().st_size == 0:
            fail(f"Required BrinaBooks file missing, symlink, or empty: {req}")

    # Validate BrinaBooks SQLite integrity
    sqlite_hot_backup(bb_dst / "catalog.sqlite3", bb_dst / ".catalog.check", args.sqlite_deadline, "books")
    (bb_dst / ".catalog.check").unlink()
    sqlite_hot_backup(bb_dst / "queue.sqlite3", bb_dst / ".queue.check", args.sqlite_deadline)
    (bb_dst / ".queue.check").unlink()
    validate_brinabooks_env(bb_dst / ".env")

    dump_path = bb_dst / "bookorbit.dump"
    pg_restore = shutil.which("pg_restore")
    if pg_restore:
        res = subprocess.run([pg_restore, "--list", str(dump_path)], capture_output=True, text=True)
        if res.returncode != 0:
            fail("bookorbit.dump failed pg_restore --list validation")

    # 2. Jellyfin SQLite DBs + etc
    jf_data = Path(args.jellyfin_data)
    jf_etc = Path(args.jellyfin_etc)
    if not jf_data.is_dir() or jf_data.is_symlink():
        fail(f"Jellyfin data dir missing or symlink: {jf_data}")
    if not jf_etc.is_dir() or jf_etc.is_symlink():
        fail(f"Jellyfin etc dir missing or symlink: {jf_etc}")
    jf_db_count = 0
    for db in sorted(jf_data.glob("*.db")):
        if not db.is_file() or db.is_symlink():
            continue
        sqlite_hot_backup(db, dest / "jellyfin" / "db" / db.name, args.sqlite_deadline)
        jf_db_count += 1
    if jf_db_count == 0:
        fail(f"No Jellyfin *.db files found in {jf_data}")
    jf_etc_count = copy_tree_no_symlinks(jf_etc, dest / "jellyfin" / "etc")
    if jf_etc_count == 0:
        fail("Jellyfin /etc directory is empty")

    # 3. qBittorrent (read-only; never stop/restart or spawn a second client)
    qbt_cfg = Path(args.qbt_config)
    qbt_bt = Path(args.qbt_bt_backup)
    if copy_tree_no_symlinks(qbt_cfg, dest / "qbittorrent" / "config") == 0:
        fail("qBittorrent config directory is empty")
    if copy_tree_no_symlinks(qbt_bt, dest / "qbittorrent" / "BT_backup") == 0:
        fail("qBittorrent BT_backup directory is empty")
    if not any(
        p.suffix in (".torrent", ".fastresume")
        for p in (dest / "qbittorrent" / "BT_backup").rglob("*")
        if p.is_file()
    ):
        fail("qBittorrent BT_backup contains no .torrent or .fastresume files")

    # 4. Five new apps (fail-safe: skip if source dir absent)
    readeck_dbs = stage_sqlite_dir(Path(args.readeck_data), dest / "readeck", args.sqlite_deadline, "Readeck")
    if readeck_dbs == 0 and (Path(args.readeck_data) / "data").is_dir():
        readeck_dbs = stage_sqlite_dir(Path(args.readeck_data) / "data", dest / "readeck", args.sqlite_deadline, "Readeck")
    sb_notes = stage_silverbullet_notes(Path(args.silverbullet_space), dest / "silverbullet")
    ebk_dbs = stage_sqlite_dir(Path(args.ezbookkeeping_data), dest / "ezbookkeeping", args.sqlite_deadline, "ezBookkeeping")
    hb_stats = stage_homebox(Path(args.homebox_data), dest / "homebox", args.sqlite_deadline)
    cd_files = stage_changedetection_allowlist(Path(args.changedetection_dir), dest / "changedetection")

    # 5. Optional allowlist files
    allowlist_count = 0
    if args.files_list:
        allowlist_count = copy_allowlist(Path(args.files_list), dest / "system")

    meta = {
        "role": "samsung",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "brinabooks_snapshot": latest_bb.name,
        "jellyfin_db_count": jf_db_count,
        "readeck_db_count": readeck_dbs,
        "silverbullet_note_count": sb_notes,
        "ezbookkeeping_db_count": ebk_dbs,
        "homebox_db_count": hb_stats["dbs"],
        "homebox_blob_count": hb_stats["blobs"],
        "changedetection_file_count": cd_files,
        "allowlist_file_count": allowlist_count,
    }
    meta_path = dest / "metadata.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    os.chmod(meta_path, 0o600)

    file_count = write_sha256_manifest(dest)
    print(f"[stage-samsung] OK: staged {file_count} files (brinabooks={latest_bb.name}, jellyfin_dbs={jf_db_count})")


if __name__ == "__main__":
    main()
