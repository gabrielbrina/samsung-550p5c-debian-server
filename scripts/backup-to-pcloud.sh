#!/usr/bin/env bash
# Encrypted off-site backup for Samsung 550P5C (Debian 13) -> /srv/dados/backups/ -> pCloud EU (rclone crypt).
#
# Invariants:
#   - Verifies /srv/dados mountpoint (not symlink, optional UUID match) and that BACKUP_ROOT resolves inside it.
#   - Validates rclone crypt backend + EU endpoint + filename/dir encryption BEFORE any staging or upload.
#   - Fails hard on missing/stale/incomplete BrinaBooks, BookOrbit, Jellyfin, or qBittorrent data.
#   - Never stops, restarts, or spawns a second qBittorrent client (MyAnonamouse 1-client rule).
#   - Uses immutable timestamped run dirs, bidirectional `rclone cryptcheck`, and strictly validated retention.
#   - --dry-run uses disposable temp staging and NEVER modifies or prunes published snapshots.
#   - Never follows symlinks (-L is intentionally omitted) and never prints secrets/tokens/.env values.
#
# Optional overrides: /etc/default/samsung-backup (must be root:root, non-symlink, not group/world-writable).
# Usage: sudo /usr/local/sbin/backup-to-pcloud.sh [--dry-run]

set -Eeuo pipefail
umask 077

DRY_RUN=false
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=true
elif [[ $# -gt 0 ]]; then
    echo "Usage: $0 [--dry-run]" >&2
    exit 1
fi

LOG_PREFIX="[samsung-backup]"
log() {
    printf '%s %s %s\n' "$(date -Is)" "$LOG_PREFIX" "$*"
}

die() {
    log "ERROR: $*" >&2
    exit 1
}

# Safely load optional site overrides only if root-owned regular file without group/world write bits.
OVERRIDE_FILE="/etc/default/samsung-backup"
if [[ -e "$OVERRIDE_FILE" || -L "$OVERRIDE_FILE" ]]; then
    [[ -f "$OVERRIDE_FILE" && ! -L "$OVERRIDE_FILE" ]] || die "${OVERRIDE_FILE} must be a regular non-symlink file."
    owner="$(stat -c '%u:%g' "$OVERRIDE_FILE")"
    mode="$(stat -c '%a' "$OVERRIDE_FILE")"
    [[ "$owner" == "0:0" ]] || die "${OVERRIDE_FILE} must be owned by root:root (found ${owner})."
    # Reject any group or world write bits (octal 0022).
    if (( (8#$mode & 8#0022) != 0 )); then
        die "${OVERRIDE_FILE} must not be group/world-writable (found mode ${mode})."
    fi
    # shellcheck source=/dev/null
    source "$OVERRIDE_FILE"
fi

DATA_MOUNT="${DATA_MOUNT:-/srv/dados}"
EXPECTED_HDD_UUID="${EXPECTED_HDD_UUID:-}"
BACKUP_ROOT="${BACKUP_ROOT:-/srv/dados/backups}"
STAGING_ROOT="${BACKUP_ROOT}/staging"
LOCK_FILE="${LOCK_FILE:-/run/samsung-backup.lock}"

BRINABOOKS_SNAPSHOTS="${BRINABOOKS_SNAPSHOTS:-/home/brina/.local/share/brinabooks/snapshots}"
MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS="${MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS:-36}"
JELLYFIN_DATA_DIR="${JELLYFIN_DATA_DIR:-/var/lib/jellyfin/data}"
JELLYFIN_ETC_DIR="${JELLYFIN_ETC_DIR:-/etc/jellyfin}"
QBT_CONFIG_DIR="${QBT_CONFIG_DIR:-/home/qbittorrent/.config/qBittorrent}"
QBT_BT_BACKUP_DIR="${QBT_BT_BACKUP_DIR:-/home/qbittorrent/.local/share/qBittorrent/BT_backup}"

# Optional bounded backup of the 5 personal apps (<= EXTRAS_MAX_MIB total).
INCLUDE_EXTRAS_BACKUP="${INCLUDE_EXTRAS_BACKUP:-true}"
EXTRAS_MAX_MIB="${EXTRAS_MAX_MIB:-50}"
READECK_DATA_DIR="${READECK_DATA_DIR:-/srv/local/readeck/data}"
SILVERBULLET_SPACE_DIR="${SILVERBULLET_SPACE_DIR:-/srv/local/silverbullet/space}"
EZBOOKKEEPING_DATA_DIR="${EZBOOKKEEPING_DATA_DIR:-/srv/local/ezbookkeeping/data}"
HOMEBOX_DATA_DIR="${HOMEBOX_DATA_DIR:-/srv/local/homebox/data}"
CHANGEDETECTION_DATA_DIR="${CHANGEDETECTION_DATA_DIR:-/srv/local/changedetection/datastore}"
BRINA_EXTRAS_ENV="${BRINA_EXTRAS_ENV:-/etc/default/brina-extras}"
PERSONAL_UTILITIES_ENV="${PERSONAL_UTILITIES_ENV:-/etc/default/personal-utilities}"

RCLONE_CONFIG="${RCLONE_CONFIG:-/root/.config/rclone/rclone.conf}"
RCLONE_REMOTE="${RCLONE_REMOTE:-pcloud-crypt:}"
REMOTE_PREFIX="${REMOTE_PREFIX:-samsung-server}"
EXPECTED_PCLOUD_HOSTNAME="${EXPECTED_PCLOUD_HOSTNAME:-eapi.pcloud.com}"
BWLIMIT="${BWLIMIT:-8M}"

LOCAL_KEEP_RUNS="${LOCAL_KEEP_RUNS:-7}"
REMOTE_KEEP_DAILY="${REMOTE_KEEP_DAILY:-14}"
REMOTE_KEEP_WEEKLY="${REMOTE_KEEP_WEEKLY:-8}"
MAX_PRUNE_PER_RUN="${MAX_PRUNE_PER_RUN:-5}"
MIN_FREE_MIB="${MIN_FREE_MIB:-1024}"
SQLITE_DEADLINE_SECONDS="${SQLITE_DEADLINE_SECONDS:-120}"

TODAY="$(date +%F)"
RUN_ID="$(date +%Y-%m-%d-%H%M%S)"
WEEK="$(date +%G-W%V)"
REMOTE_BASE="${RCLONE_REMOTE%/}/${REMOTE_PREFIX}"

validate_pos_int() {
    local name="$1" val="$2" min="$3" max="$4"
    [[ "$val" =~ ^[1-9][0-9]*$ ]] || die "${name} must be a positive base-10 integer without leading zeros (got '${val}')."
    if (( val < min || val > max )); then
        die "${name} must be between ${min} and ${max} (got ${val})."
    fi
}

# 1. Pre-flight validation (no writes yet)
[[ "$(id -u)" -eq 0 ]] || die "Must run as root to read service configs and ${RCLONE_CONFIG}."
for bin in rclone python3 flock findmnt stat df sha256sum install; do
    command -v "$bin" >/dev/null 2>&1 || die "Required command '${bin}' is not installed."
done

validate_pos_int "LOCAL_KEEP_RUNS" "$LOCAL_KEEP_RUNS" 2 365
validate_pos_int "REMOTE_KEEP_DAILY" "$REMOTE_KEEP_DAILY" 3 365
validate_pos_int "REMOTE_KEEP_WEEKLY" "$REMOTE_KEEP_WEEKLY" 2 104
validate_pos_int "MAX_PRUNE_PER_RUN" "$MAX_PRUNE_PER_RUN" 1 50
validate_pos_int "MIN_FREE_MIB" "$MIN_FREE_MIB" 128 1048576
validate_pos_int "SQLITE_DEADLINE_SECONDS" "$SQLITE_DEADLINE_SECONDS" 10 1800
validate_pos_int "MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS" "$MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS" 1 168
validate_pos_int "EXTRAS_MAX_MIB" "$EXTRAS_MAX_MIB" 1 1024

# Scrub ALL RCLONE_* env vars so external overrides (e.g. RCLONE_CRYPT_NO_DATA_ENCRYPTION=true) cannot bypass encryption.
for var in $(compgen -v RCLONE_ || true); do
    if [[ "$var" != "RCLONE_CONFIG" && "$var" != "RCLONE_REMOTE" ]]; then
        unset "$var"
    fi
done

# Validate remote syntax strictly: must be "<name>:" with no path or local path fallback.
[[ "$RCLONE_REMOTE" =~ ^[A-Za-z0-9._-]+:$ ]] \
    || die "RCLONE_REMOTE must be a remote name ending in ':' (got '${RCLONE_REMOTE}')."
[[ "$REMOTE_PREFIX" =~ ^[A-Za-z0-9._/-]+$ && "$REMOTE_PREFIX" != /* && "$REMOTE_PREFIX" != *..* ]] \
    || die "REMOTE_PREFIX must be a safe relative path (got '${REMOTE_PREFIX}')."

# Verify /srv/dados is a real mountpoint (not symlink) and optionally match its filesystem UUID.
[[ ! -L "$DATA_MOUNT" ]] || die "${DATA_MOUNT} is a symlink. Aborting."
mountpoint -q "$DATA_MOUNT" || die "${DATA_MOUNT} is not mounted. Refusing to write backups to OS SSD."
canonical_mount="$(readlink -f -- "$DATA_MOUNT")"
if [[ -n "$EXPECTED_HDD_UUID" ]]; then
    actual_uuid="$(findmnt -n -o UUID -- "$canonical_mount" || true)"
    [[ "$actual_uuid" == "$EXPECTED_HDD_UUID" ]] \
        || die "${DATA_MOUNT} UUID mismatch (expected '${EXPECTED_HDD_UUID}', got '${actual_uuid}')."
fi

# Verify BACKUP_ROOT resolves strictly inside DATA_MOUNT and has no symlink components BEFORE mkdir/chmod.
check_no_symlink_components() {
    local p="$1"
    local cur=""
    IFS='/' read -r -a parts <<< "$p"
    for part in "${parts[@]}"; do
        [[ -n "$part" ]] || continue
        cur="${cur}/${part}"
        if [[ -L "$cur" ]]; then
            die "Path component '${cur}' is a symlink. Aborting."
        fi
    done
}
check_no_symlink_components "$DATA_MOUNT"
check_no_symlink_components "$BACKUP_ROOT"
check_no_symlink_components "$STAGING_ROOT"
canonical_backup_root="$(readlink -m -- "$BACKUP_ROOT")"
[[ "$canonical_backup_root" == "${canonical_mount}/"* ]] \
    || die "BACKUP_ROOT (${canonical_backup_root}) must reside strictly inside ${canonical_mount}/."

# Verify rclone config exists and is locked down, then enforce crypt + pCloud EU BEFORE any staging or upload.
[[ -f "$RCLONE_CONFIG" && ! -L "$RCLONE_CONFIG" ]] || die "rclone config not found (or is symlink) at ${RCLONE_CONFIG}."
export RCLONE_CONFIG

rclone_cfg_owner="$(stat -c '%u:%g' "$RCLONE_CONFIG")"
rclone_cfg_mode="$(stat -c '%a' "$RCLONE_CONFIG")"
[[ "$rclone_cfg_owner" == "0:0" ]] || die "${RCLONE_CONFIG} must be owned by root:root (found ${rclone_cfg_owner})."
if (( (8#$rclone_cfg_mode & 8#0077) != 0 )); then
    die "${RCLONE_CONFIG} must not be group/world-accessible (expected 600, found ${rclone_cfg_mode})."
fi

remote_name="${RCLONE_REMOTE%:}"
python3 - "$remote_name" "$EXPECTED_PCLOUD_HOSTNAME" <<'PY'
import json, subprocess, sys

remote_name = sys.argv[1]
expected_host = sys.argv[2]

res = subprocess.run(["rclone", "config", "dump"], capture_output=True, text=True)
if res.returncode != 0:
    raise SystemExit("Failed to inspect rclone configuration via `rclone config dump`.")

cfg = json.loads(res.stdout)
if remote_name not in cfg:
    raise SystemExit(f"Remote '{remote_name}:' is not defined in rclone config.")

rc = cfg[remote_name]
if rc.get("type") != "crypt":
    raise SystemExit(f"Remote '{remote_name}:' MUST be type=crypt (got '{rc.get('type')}'). Refusing unencrypted upload.")

if rc.get("filename_encryption", "standard") != "standard":
    raise SystemExit(f"Remote '{remote_name}:' must use filename_encryption=standard.")
if str(rc.get("directory_name_encryption", "true")).lower() != "true":
    raise SystemExit(f"Remote '{remote_name}:' must have directory_name_encryption=true.")
if str(rc.get("no_data_encryption", "false")).lower() not in ("", "false", "0"):
    raise SystemExit(f"Remote '{remote_name}:' has no_data_encryption enabled! Refusing plaintext content upload.")
if not rc.get("password") or not rc.get("password2"):
    raise SystemExit(f"Remote '{remote_name}:' must define both password and password2 (salt).")

underlying = rc.get("remote", "")
if ":" not in underlying:
    raise SystemExit(f"Crypt remote '{remote_name}:' underlying remote '{underlying}' must be a named remote, not a local path.")
base_name = underlying.split(":", 1)[0]
if base_name not in cfg:
    raise SystemExit(f"Underlying remote '{base_name}:' not found in rclone config.")
bc = cfg[base_name]
if bc.get("type") != "pcloud":
    raise SystemExit(f"Underlying remote '{base_name}:' must be type=pcloud (got '{bc.get('type')}').")
if bc.get("hostname") != expected_host:
    raise SystemExit(f"Underlying pCloud remote '{base_name}:' hostname must be '{expected_host}' (got '{bc.get('hostname')}').")
PY

# Verify sufficient free space on DATA_MOUNT before staging.
avail_mib="$(df -Pm -- "$canonical_mount" | awk 'NR==2 {print $4}')"
[[ "$avail_mib" =~ ^[0-9]+$ ]] || die "Could not determine free space on ${canonical_mount}."
(( avail_mib >= MIN_FREE_MIB )) || die "Insufficient free space on ${canonical_mount}: ${avail_mib} MiB < ${MIN_FREE_MIB} MiB."

# Acquire exclusive lock.
exec 9>"$LOCK_FILE"
flock -n 9 || die "Another backup instance is already running (${LOCK_FILE})."

# Provision root-only staging hierarchy.
install -d -m 700 -o root -g root "$BACKUP_ROOT" "$STAGING_ROOT"

# Reconcile abandoned .creating.* dirs older than 24h (only under lock, never touching active temp dir).
find "$STAGING_ROOT" -maxdepth 1 -type d -name '.creating.*' -mmin +1440 -exec rm -rf -- {} +

TEMP_DIR="$(mktemp -d "${STAGING_ROOT}/.creating.XXXXXXXX")"
cleanup() {
    if [[ -n "${TEMP_DIR:-}" && -d "$TEMP_DIR" ]]; then
        rm -rf -- "$TEMP_DIR"
    fi
}
trap cleanup EXIT

install -d -m 700 -o root -g root \
    "$TEMP_DIR/brinabooks" \
    "$TEMP_DIR/jellyfin/db" \
    "$TEMP_DIR/jellyfin/etc" \
    "$TEMP_DIR/qbittorrent/config" \
    "$TEMP_DIR/qbittorrent/BT_backup"

# Helper to verify SQLite DBs with a hard wall-clock deadline and non-empty schema.
sqlite_hot_backup() {
    local src="$1" dst="$2" deadline_s="$3" required_table="${4:-}"
    python3 - "$src" "$dst" "$deadline_s" "$required_table" <<'PY'
from pathlib import Path
import contextlib, sqlite3, sys, time

src_path = Path(sys.argv[1])
dst_path = Path(sys.argv[2])
deadline_s = int(sys.argv[3])
required_table = sys.argv[4]
deadline = time.monotonic() + deadline_s

if not src_path.is_file() or src_path.is_symlink():
    raise SystemExit(f"SQLite source is not a regular non-symlink file: {src_path}")

def check_deadline(status, remaining, total):
    if time.monotonic() > deadline:
        raise TimeoutError(f"SQLite backup exceeded {deadline_s}s deadline for {src_path.name}")

uri = src_path.resolve(strict=True).as_uri() + "?mode=ro"
with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10)) as src, \
     contextlib.closing(sqlite3.connect(dst_path)) as dst:
    src.backup(dst, pages=100, progress=check_deadline, sleep=0.25)
    check = dst.execute("PRAGMA quick_check").fetchone()[0]
    if check != "ok":
        raise SystemExit(f"SQLite quick_check failed for {src_path.name}: {check}")
    if dst_path.stat().st_size == 0:
        raise SystemExit(f"SQLite backup is empty for {src_path.name}")
    tables = {r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if not tables:
        raise SystemExit(f"SQLite backup has zero tables: {src_path.name}")
    if required_table and required_table not in tables:
        raise SystemExit(f"SQLite backup {src_path.name} missing required table '{required_table}'.")
PY
}

# 2. Stage and strictly validate latest BrinaBooks + BookOrbit snapshot
[[ -d "$BRINABOOKS_SNAPSHOTS" && ! -L "$BRINABOOKS_SNAPSHOTS" ]] \
    || die "BrinaBooks snapshots directory missing or symlink: ${BRINABOOKS_SNAPSHOTS}."

latest_bb="$(python3 - "$BRINABOOKS_SNAPSHOTS" "$MAX_BRINABOOKS_SNAPSHOT_AGE_HOURS" <<'PY'
from datetime import datetime, timezone
from pathlib import Path
import re, sys

root = Path(sys.argv[1])
max_age_h = int(sys.argv[2])
dirs = sorted(
    d for d in root.iterdir()
    if re.fullmatch(r'[0-9]{8}-[0-9]{6}', d.name) and d.is_dir() and not d.is_symlink()
)
if not dirs:
    raise SystemExit("No BrinaBooks YYYYMMDD-HHMMSS snapshot directory found.")

latest = dirs[-1]
# Enforce snapshot freshness using local timestamp encoded in directory name.
snap_dt = datetime.strptime(latest.name, "%Y%m%d-%H%M%S").astimezone()
age_h = (datetime.now(timezone.utc) - snap_dt.astimezone(timezone.utc)).total_seconds() / 3600.0
if age_h < -1.0:
    raise SystemExit(f"Latest BrinaBooks snapshot '{latest.name}' is in the future ({age_h:.1f}h).")
if age_h > max_age_h:
    raise SystemExit(f"Latest BrinaBooks snapshot '{latest.name}' is stale ({age_h:.1f}h > {max_age_h}h).")

print(latest)
PY
)" || die "BrinaBooks snapshot discovery/freshness check failed."

log "Staging BrinaBooks snapshot: $(basename "$latest_bb")"
cp -a --no-dereference "$latest_bb"/. "$TEMP_DIR/brinabooks/"

for req_file in catalog.sqlite3 queue.sqlite3 .env login.sha256; do
    path="$TEMP_DIR/brinabooks/$req_file"
    [[ -f "$path" && ! -L "$path" && -s "$path" ]] \
        || die "Required BrinaBooks file missing, symlink, or empty: ${req_file}."
done

# Validate BrinaBooks SQLite backups and expected schema.
sqlite_hot_backup "$TEMP_DIR/brinabooks/catalog.sqlite3" "$TEMP_DIR/brinabooks/catalog.sqlite3.check" "$SQLITE_DEADLINE_SECONDS" "books"
rm -f -- "$TEMP_DIR/brinabooks/catalog.sqlite3.check"
sqlite_hot_backup "$TEMP_DIR/brinabooks/queue.sqlite3" "$TEMP_DIR/brinabooks/queue.sqlite3.check" "$SQLITE_DEADLINE_SECONDS"
rm -f -- "$TEMP_DIR/brinabooks/queue.sqlite3.check"

# Validate exactly one 64-hex AI_ENCRYPTION_KEY in .env without printing its value.
python3 - "$TEMP_DIR/brinabooks/.env" <<'PY'
from pathlib import Path
import re, sys

lines = Path(sys.argv[1]).read_text(encoding="utf-8", errors="strict").splitlines()
matches = [ln for ln in lines if ln.startswith("AI_ENCRYPTION_KEY=")]
if len(matches) != 1:
    raise SystemExit(f"Expected exactly 1 AI_ENCRYPTION_KEY entry in .env, found {len(matches)}.")
value = matches[0].split("=", 1)[1].strip()
if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
    value = value[1:-1]
if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
    raise SystemExit("AI_ENCRYPTION_KEY in .env is not a valid 64-character hex key.")
PY

# BookOrbit PostgreSQL dump is mandatory (no bypass flag).
dump_path="$TEMP_DIR/brinabooks/bookorbit.dump"
[[ -f "$dump_path" && ! -L "$dump_path" && -s "$dump_path" ]] \
    || die "Required BookOrbit database dump missing, symlink, or empty: bookorbit.dump."
if command -v pg_restore >/dev/null 2>&1; then
    pg_restore --list "$dump_path" >/dev/null \
        || die "bookorbit.dump failed pg_restore --list validation."
else
    log "WARNING: pg_restore not installed on host; skipping archive TOC verification for bookorbit.dump."
fi

# 3. Stage Jellyfin DB (hot SQLite backup with deadline, require >= 1 DB) + /etc/jellyfin
[[ -d "$JELLYFIN_DATA_DIR" && ! -L "$JELLYFIN_DATA_DIR" ]] \
    || die "Jellyfin data dir missing or symlink: ${JELLYFIN_DATA_DIR}."
[[ -d "$JELLYFIN_ETC_DIR" && ! -L "$JELLYFIN_ETC_DIR" ]] \
    || die "Jellyfin config dir missing or symlink: ${JELLYFIN_ETC_DIR}."

log "Taking hot SQLite backups of Jellyfin databases in ${JELLYFIN_DATA_DIR}"
jf_count=0
shopt -s nullglob
for db_path in "$JELLYFIN_DATA_DIR"/*.db; do
    [[ -f "$db_path" && ! -L "$db_path" ]] || continue
    sqlite_hot_backup "$db_path" "$TEMP_DIR/jellyfin/db/$(basename "$db_path")" "$SQLITE_DEADLINE_SECONDS"
    jf_count=$((jf_count + 1))
done
shopt -u nullglob
(( jf_count > 0 )) || die "No Jellyfin *.db files found in ${JELLYFIN_DATA_DIR}."
log "Backed up ${jf_count} Jellyfin SQLite database(s)."

log "Staging Jellyfin config from ${JELLYFIN_ETC_DIR}"
cp -a --no-dereference "$JELLYFIN_ETC_DIR"/. "$TEMP_DIR/jellyfin/etc/"
[[ -n "$(find "$TEMP_DIR/jellyfin/etc" -type f -print -quit)" ]] \
    || die "Staged Jellyfin /etc directory is empty."

# 4. Stage qBittorrent config + BT_backup (read-only; NEVER stop/restart or spawn a 2nd client)
[[ -d "$QBT_CONFIG_DIR" && ! -L "$QBT_CONFIG_DIR" ]] \
    || die "qBittorrent config dir missing or symlink: ${QBT_CONFIG_DIR}. Check /etc/default/samsung-backup."
[[ -d "$QBT_BT_BACKUP_DIR" && ! -L "$QBT_BT_BACKUP_DIR" ]] \
    || die "qBittorrent BT_backup dir missing or symlink: ${QBT_BT_BACKUP_DIR}. Check /etc/default/samsung-backup."

log "Staging qBittorrent config from ${QBT_CONFIG_DIR}"
cp -a --no-dereference "$QBT_CONFIG_DIR"/. "$TEMP_DIR/qbittorrent/config/"
[[ -n "$(find "$TEMP_DIR/qbittorrent/config" -type f -print -quit)" ]] \
    || die "Staged qBittorrent config directory is empty."

log "Staging qBittorrent BT_backup from ${QBT_BT_BACKUP_DIR}"
cp -a --no-dereference "$QBT_BT_BACKUP_DIR"/. "$TEMP_DIR/qbittorrent/BT_backup/"
[[ -n "$(find "$TEMP_DIR/qbittorrent/BT_backup" -type f \( -name '*.torrent' -o -name '*.fastresume' \) -print -quit)" ]] \
    || die "Staged qBittorrent BT_backup contains no .torrent or .fastresume files."

# 4b. Optional bounded staging of the 5 personal apps (<= EXTRAS_MAX_MIB MiB total).
if [[ "${INCLUDE_EXTRAS_BACKUP,,}" == "true" ]]; then
    log "Staging optional extras apps (cap: ${EXTRAS_MAX_MIB} MiB total)"
    extras_root="$TEMP_DIR/extras"
    install -d -m 700 -o root -g root "$extras_root"

    # Readeck: hot SQLite backup (db.sqlite3 or *.sqlite3/*.db) + config.toml
    if [[ -d "$READECK_DATA_DIR" && ! -L "$READECK_DATA_DIR" ]]; then
        install -d -m 700 -o root -g root "$extras_root/readeck"
        readeck_db_count=0
        if [[ -f "$READECK_DATA_DIR/db.sqlite3" && ! -L "$READECK_DATA_DIR/db.sqlite3" ]]; then
            sqlite_hot_backup "$READECK_DATA_DIR/db.sqlite3" "$extras_root/readeck/db.sqlite3" "$SQLITE_DEADLINE_SECONDS"
            readeck_db_count=1
        else
            shopt -s nullglob
            for rdb in "$READECK_DATA_DIR"/*.sqlite3 "$READECK_DATA_DIR"/*.db; do
                [[ -f "$rdb" && ! -L "$rdb" ]] || continue
                sqlite_hot_backup "$rdb" "$extras_root/readeck/$(basename "$rdb")" "$SQLITE_DEADLINE_SECONDS"
                readeck_db_count=$((readeck_db_count + 1))
            done
            shopt -u nullglob
        fi
        if [[ -f "$READECK_DATA_DIR/config.toml" && ! -L "$READECK_DATA_DIR/config.toml" ]]; then
            cp -a --no-dereference "$READECK_DATA_DIR/config.toml" "$extras_root/readeck/config.toml"
        fi
        log "Staged Readeck (${readeck_db_count} SQLite DB(s))."
    else
        log "Skipping Readeck (directory absent or symlink: ${READECK_DATA_DIR})."
    fi

    # SilverBullet: *.md files only (exclude .silverbullet.db*, Library/, caches, symlinks)
    if [[ -d "$SILVERBULLET_SPACE_DIR" && ! -L "$SILVERBULLET_SPACE_DIR" ]]; then
        sb_count="$(python3 - "$SILVERBULLET_SPACE_DIR" "$extras_root/silverbullet" <<'PY'
from pathlib import Path
import os, shutil, sys

src_root = Path(sys.argv[1])
dst_root = Path(sys.argv[2])
excluded_dirs = {"Library", ".cache", "__pycache__"}
copied = 0

for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
    cur = Path(dirpath)
    # Prune excluded directories and symlinks in-place.
    dirnames[:] = [
        d for d in sorted(dirnames)
        if d not in excluded_dirs
        and not d.startswith(".silverbullet")
        and not (cur / d).is_symlink()
    ]
    for fname in sorted(filenames):
        if fname.startswith(".silverbullet.db") or not fname.endswith(".md"):
            continue
        src = cur / fname
        if src.is_symlink() or not src.is_file():
            continue
        rel = src.relative_to(src_root)
        dst = dst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)
        copied += 1

print(copied)
PY
)" || die "Failed to stage SilverBullet markdown files."
        log "Staged SilverBullet (${sb_count} markdown file(s))."
    else
        log "Skipping SilverBullet (directory absent or symlink: ${SILVERBULLET_SPACE_DIR})."
    fi

    # ezBookkeeping: hot SQLite backup + optional /etc/default/brina-extras
    if [[ -d "$EZBOOKKEEPING_DATA_DIR" && ! -L "$EZBOOKKEEPING_DATA_DIR" ]]; then
        install -d -m 700 -o root -g root "$extras_root/ezbookkeeping"
        ez_db="$EZBOOKKEEPING_DATA_DIR/ezbookkeeping.db"
        if [[ -f "$ez_db" && ! -L "$ez_db" ]]; then
            sqlite_hot_backup "$ez_db" "$extras_root/ezbookkeeping/ezbookkeeping.db" "$SQLITE_DEADLINE_SECONDS"
        fi
        if [[ -f "$BRINA_EXTRAS_ENV" && ! -L "$BRINA_EXTRAS_ENV" ]]; then
            cp -a --no-dereference "$BRINA_EXTRAS_ENV" "$extras_root/ezbookkeeping/brina-extras.env"
        fi
        log "Staged ezBookkeeping."
    else
        log "Skipping ezBookkeeping (directory absent or symlink: ${EZBOOKKEEPING_DATA_DIR})."
    fi

    # Homebox: hot SQLite backup (excludes data/blobs/) + optional /etc/default/personal-utilities
    if [[ -d "$HOMEBOX_DATA_DIR" && ! -L "$HOMEBOX_DATA_DIR" ]]; then
        install -d -m 700 -o root -g root "$extras_root/homebox"
        hb_db="$HOMEBOX_DATA_DIR/homebox.db"
        if [[ -f "$hb_db" && ! -L "$hb_db" ]]; then
            sqlite_hot_backup "$hb_db" "$extras_root/homebox/homebox.db" "$SQLITE_DEADLINE_SECONDS"
        fi
        if [[ -f "$PERSONAL_UTILITIES_ENV" && ! -L "$PERSONAL_UTILITIES_ENV" ]]; then
            cp -a --no-dereference "$PERSONAL_UTILITIES_ENV" "$extras_root/homebox/personal-utilities.env"
        fi
        log "Staged Homebox (excluding data/blobs/)."
    else
        log "Skipping Homebox (directory absent or symlink: ${HOMEBOX_DATA_DIR})."
    fi

    # ChangeDetection: validated JSON allowlist ONLY (no history/png/br/gz)
    if [[ -d "$CHANGEDETECTION_DATA_DIR" && ! -L "$CHANGEDETECTION_DATA_DIR" ]]; then
        cd_count="$(python3 - "$CHANGEDETECTION_DATA_DIR" "$extras_root/changedetection" <<'PY'
from pathlib import Path
import json, sys, uuid

src_root = Path(sys.argv[1])
dst_root = Path(sys.argv[2])
allowed_root = ("url-watches.json", "changedetection.json")
allowed_uuid_files = ("watch.json", "tag.json")

def is_valid_uuid(name: str) -> bool:
    try:
        return str(uuid.UUID(name)) == name.lower()
    except ValueError:
        return False

def read_valid_json(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"ChangeDetection allowlisted file is symlink or non-regular: {path}")
    raw = path.read_bytes()
    json.loads(raw.decode("utf-8"))
    return raw

copied = 0
for fname in allowed_root:
    cand = src_root / fname
    if cand.exists() or cand.is_symlink():
        raw = read_valid_json(cand)
        dst = dst_root / fname
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        copied += 1

for entry in sorted(src_root.iterdir(), key=lambda p: p.name):
    if entry.is_symlink():
        if is_valid_uuid(entry.name):
            raise SystemExit(f"Symlinked ChangeDetection UUID dir rejected: {entry}")
        continue
    if not entry.is_dir() or not is_valid_uuid(entry.name):
        continue
    for fname in allowed_uuid_files:
        cand = entry / fname
        if cand.exists() or cand.is_symlink():
            raw = read_valid_json(cand)
            dst = dst_root / entry.name / fname
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
            copied += 1

print(copied)
PY
)" || die "Failed to stage ChangeDetection JSON allowlist."
        log "Staged ChangeDetection (${cd_count} validated JSON file(s))."
    else
        log "Skipping ChangeDetection (directory absent or symlink: ${CHANGEDETECTION_DATA_DIR})."
    fi

    # Remove extras dir if none of the optional apps existed yet.
    if [[ -z "$(find "$extras_root" -type f -print -quit)" ]]; then
        rm -rf -- "$extras_root"
        log "No extras app data present yet; skipped empty extras directory."
    else
        extras_bytes="$(python3 - "$extras_root" "$EXTRAS_MAX_MIB" <<'PY'
from pathlib import Path
import sys

root = Path(sys.argv[1])
max_mib = int(sys.argv[2])
cap_bytes = max_mib * 1024 * 1024
total = sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())
if total > cap_bytes:
    raise SystemExit(
        f"Extras staging size ({total} bytes) exceeds EXTRAS_MAX_MIB={max_mib} ({cap_bytes} bytes)."
    )
print(total)
PY
)" || die "Extras backup exceeded ${EXTRAS_MAX_MIB} MiB cap."
        log "Extras staging total size: ${extras_bytes} bytes (cap: ${EXTRAS_MAX_MIB} MiB)."
    fi
fi

# Reject any symlinks inside the staged tree before hashing/uploading.
if find "$TEMP_DIR" -type l -print -quit | grep -q .; then
    die "Unexpected symlink detected inside staged backup directory. Aborting."
fi

# Enforce root:root ownership and restrictive permissions on staged tree.
chown -R root:root "$TEMP_DIR"
find "$TEMP_DIR" -type d -exec chmod 700 {} +
find "$TEMP_DIR" -type f -exec chmod 600 {} +

# 5. Generate non-empty SHA-256 manifest inside staging directory
(
    cd "$TEMP_DIR"
    find . -type f ! -name 'SHA256SUMS' -print0 | sort -z | xargs -0 -r sha256sum > SHA256SUMS
    [[ -s SHA256SUMS ]] || exit 1
) || die "Failed to generate non-empty SHA256SUMS manifest."
chmod 600 "$TEMP_DIR/SHA256SUMS"
chown root:root "$TEMP_DIR/SHA256SUMS"

rclone_common=(
    --bwlimit "$BWLIMIT"
    --transfers 4
    --checkers 8
    --tpslimit 10
    --low-level-retries 15
    --retries 5
    --timeout 5m
    --stats 30s
    --stats-one-line
)

# Dry-run MUST NOT publish, mutate, or prune any local or remote snapshots.
if "$DRY_RUN"; then
    log "DRY-RUN: Staging verified in disposable temp dir (no local snapshot published)."
    log "DRY-RUN: Would upload -> ${REMOTE_BASE}/daily/${RUN_ID}"
    rclone copy "$TEMP_DIR" "${REMOTE_BASE}/daily/${RUN_ID}" "${rclone_common[@]}" --dry-run
    log "DRY-RUN: Complete (no cryptcheck, weekly copy, or pruning executed)."
    exit 0
fi

# Atomically publish immutable local run directory.
RUN_DIR="${STAGING_ROOT}/${RUN_ID}"
[[ ! -e "$RUN_DIR" ]] || die "Run directory '${RUN_DIR}' already exists."
mv -T "$TEMP_DIR" "$RUN_DIR"
TEMP_DIR=""

# 6. Unidirectional encrypted upload to immutable remote run path (never -L)
log "Uploading encrypted backup to ${REMOTE_BASE}/daily/${RUN_ID}"
rclone copy "$RUN_DIR" "${REMOTE_BASE}/daily/${RUN_ID}" "${rclone_common[@]}"

# Helper: bidirectional cryptcheck that rejects unchecked files and zero-match runs.
verify_cryptcheck() {
    local local_dir="$1" remote_dir="$2" label="$3"
    local cc_out
    if ! cc_out="$(rclone cryptcheck "$local_dir" "$remote_dir" --checkers 8 --tpslimit 10 --log-level NOTICE 2>&1)"; then
        printf '%s\n' "$cc_out" >&2
        die "cryptcheck failed for ${label} (${remote_dir})."
    fi
    python3 - "$label" "$cc_out" <<'PY'
import re, sys
label, out = sys.argv[1], sys.argv[2]
low = out.lower()
if "could not be checked" in low or "unchecked" in low or "error" in low:
    raise SystemExit(f"cryptcheck reported unchecked/error items for {label}:\n{out}")
m = re.search(r"([0-9]+)\s+matching files", out)
if m and int(m.group(1)) == 0:
    raise SystemExit(f"cryptcheck reported 0 matching files for {label}.")
PY
}

# 7. Bidirectional cryptcheck (NO --one-way) before writing .verified marker or pruning
log "Verifying daily upload with bidirectional rclone cryptcheck..."
verify_cryptcheck "$RUN_DIR" "${REMOTE_BASE}/daily/${RUN_ID}" "daily/${RUN_ID}"

# 8. Weekly snapshot (catch-up safe: requires remote .verified marker, verifies weekly copy too)
weekly_needed=true
if rclone lsf "${REMOTE_BASE}/weekly/${WEEK}/.verified" >/dev/null 2>&1; then
    weekly_needed=false
fi

if "$weekly_needed"; then
    log "Creating weekly snapshot: ${REMOTE_BASE}/weekly/${WEEK}"
    rclone copy "${REMOTE_BASE}/daily/${RUN_ID}" "${REMOTE_BASE}/weekly/${WEEK}" "${rclone_common[@]}"
    log "Verifying weekly snapshot with rclone cryptcheck..."
    verify_cryptcheck "$RUN_DIR" "${REMOTE_BASE}/weekly/${WEEK}" "weekly/${WEEK}"
fi

# Record completion marker locally AND upload to verified remote snapshot(s).
date -Is > "${RUN_DIR}/.verified"
chmod 600 "${RUN_DIR}/.verified"
rclone copyto "${RUN_DIR}/.verified" "${REMOTE_BASE}/daily/${RUN_ID}/.verified" "${rclone_common[@]}"
if "$weekly_needed"; then
    rclone copyto "${RUN_DIR}/.verified" "${REMOTE_BASE}/weekly/${WEEK}/.verified" "${rclone_common[@]}"
fi

# 9. Retention pruning (Python-only date/count math; only counts .verified runs; global deletion cap)
prune_local() {
    local keep="$1" current_name="$2" max_del="$3"
    python3 - "$STAGING_ROOT" "$keep" "$current_name" "$max_del" <<'PY'
from datetime import datetime
from pathlib import Path
import re, shutil, sys

root = Path(sys.argv[1])
keep = int(sys.argv[2])
current_name = sys.argv[3]
max_del = int(sys.argv[4])
now = datetime.now()

valid = []
for d in root.iterdir():
    if not d.is_dir() or d.is_symlink():
        continue
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}', d.name):
        continue
    try:
        dt = datetime.strptime(d.name, "%Y-%m-%d-%H%M%S")
    except ValueError:
        continue
    if dt > now:
        continue
    if not (d / ".verified").is_file():
        continue
    valid.append(d)

valid.sort(key=lambda p: p.name)
if len(valid) <= keep:
    sys.exit(0)

candidates = [d for d in valid[:-keep] if d.name != current_name][:max_del]
for old in candidates:
    print(f"Pruning local staging dir: {old.name}")
    shutil.rmtree(old)
PY
}

REMOTE_PRUNED_TOTAL=0
prune_remote() {
    local subdir="$1" kind="$2" keep="$3" protect_name="$4" max_total="$5"
    local remaining=$(( max_total - REMOTE_PRUNED_TOTAL ))
    if (( remaining <= 0 )); then
        log "Global prune cap (${max_total}) reached; skipping further remote pruning in ${subdir}."
        return 0
    fi
    local remote_dir="${REMOTE_BASE}/${subdir}"

    local raw_lsf
    if ! raw_lsf="$(rclone lsf "$remote_dir" --dirs-only 2>&1)"; then
        die "Failed to list '${remote_dir}' for pruning: ${raw_lsf}"
    fi

    local to_delete
    to_delete="$(python3 - "$kind" "$keep" "$protect_name" "$remaining" "$raw_lsf" <<'PY'
from datetime import date, datetime
import re, sys

kind = sys.argv[1]
keep = int(sys.argv[2])
protect_name = sys.argv[3]
remaining = int(sys.argv[4])
raw = sys.argv[5]
now = datetime.now()
cur_iso = date.today().isocalendar()[:2]

valid = []
for line in raw.splitlines():
    name = line.strip().rstrip("/")
    if not name:
        continue
    if kind == "daily":
        if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}', name):
            try:
                dt = datetime.strptime(name, "%Y-%m-%d-%H%M%S")
                if dt <= now:
                    valid.append(name)
            except ValueError:
                pass
        elif re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', name):
            try:
                d = date.fromisoformat(name)
                if d <= now.date():
                    valid.append(name)
            except ValueError:
                pass
    elif kind == "weekly":
        if re.fullmatch(r'[0-9]{4}-W[0-9]{2}', name):
            y, w = name.split("-W")
            try:
                yi, wi = int(y), int(w)
                date.fromisocalendar(yi, wi, 1)
                if (yi, wi) <= cur_iso:
                    valid.append(name)
            except ValueError:
                pass

valid = sorted(set(valid))
if len(valid) <= keep or remaining <= 0:
    sys.exit(0)

candidates = [n for n in valid[:-keep] if n != protect_name][:remaining]
for n in candidates:
    print(n)
PY
)" || die "Failed to compute retention candidates for '${remote_dir}'."

    if [[ -n "$to_delete" ]]; then
        while IFS= read -r old_name; do
            [[ -n "$old_name" ]] || continue
            # Only prune snapshots whose completion marker exists so interrupted uploads aren't miscounted.
            if ! rclone lsf "${remote_dir}/${old_name}/.verified" >/dev/null 2>&1; then
                log "Skipping unverified remote dir during pruning: ${remote_dir}/${old_name}"
                continue
            fi
            log "Pruning remote snapshot: ${remote_dir}/${old_name}"
            rclone purge "${remote_dir}/${old_name}"
            REMOTE_PRUNED_TOTAL=$((REMOTE_PRUNED_TOTAL + 1))
        done <<< "$to_delete"
    fi
}

log "Applying retention (local=${LOCAL_KEEP_RUNS}, remote daily=${REMOTE_KEEP_DAILY}, remote weekly=${REMOTE_KEEP_WEEKLY}, global_max_prune=${MAX_PRUNE_PER_RUN})"
prune_local "$LOCAL_KEEP_RUNS" "$RUN_ID" "$MAX_PRUNE_PER_RUN"
prune_remote "daily" "daily" "$REMOTE_KEEP_DAILY" "$RUN_ID" "$MAX_PRUNE_PER_RUN"
prune_remote "weekly" "weekly" "$REMOTE_KEEP_WEEKLY" "$WEEK" "$MAX_PRUNE_PER_RUN"

log "Backup complete and verified: ${RUN_ID}"
