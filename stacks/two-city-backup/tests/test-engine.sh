#!/usr/bin/env bash
# Offline tests for two-city, two-city-preflight, stage-samsung.py, and stage-surface.py.
# Covers positive flow + negative cases:
#   missing mount, wrong UUID, symlinked workdir, stale BrinaBooks, missing BookOrbit dump,
#   corrupt SQLite, wrong password, repo ID mismatch, retention without verify, unresolved placeholders.

set -Eeuo pipefail

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPTS="${STACK_DIR}/scripts"
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT

PASS=0
FAIL=0

pass() {
    echo "PASS: $1"
    PASS=$((PASS + 1))
}

fail() {
    echo "FAIL: $1" >&2
    FAIL=$((FAIL + 1))
}

expect_fail() {
    local label="$1"
    shift
    if "$@" >/dev/null 2>&1; then
        fail "$label (expected non-zero exit)"
    else
        pass "$label"
    fi
}

expect_ok() {
    local label="$1"
    shift
    if "$@" >/dev/null 2>&1; then
        pass "$label"
    else
        fail "$label (expected exit 0)"
    fi
}

# Build mock binaries on PATH (restic, mountpoint, findmnt, flock)
BIN="${TMP}/bin"
mkdir -p "$BIN"

cat > "${BIN}/mountpoint" <<'EOF'
#!/usr/bin/env bash
[[ "${MOCK_MOUNTED:-1}" == "1" ]]
EOF
chmod +x "${BIN}/mountpoint"

cat > "${BIN}/findmnt" <<'EOF'
#!/usr/bin/env bash
echo "${MOCK_UUID:-4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7}"
EOF
chmod +x "${BIN}/findmnt"

cat > "${BIN}/pg_restore" <<'EOF'
#!/usr/bin/env bash
# Offline mock: accept synthetic PGDMP-* test dumps, reject anything else.
file="${@: -1}"
[[ -f "$file" ]] && head -c 6 "$file" | grep -q '^PGDMP-'
EOF
chmod +x "${BIN}/pg_restore"

cat > "${BIN}/restic" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
cmd=""
args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        -o) shift 2 ;;
        *)
            if [[ -z "$cmd" ]]; then cmd="$1"; else args+=("$1"); fi
            shift
            ;;
    esac
done
case "$cmd" in
    version)
        echo "restic ${MOCK_RESTIC_VERSION:-0.18.1} compiled with go1.24"
        ;;
    init)
        echo "created restic repository"
        ;;
    cat)
        if [[ "${MOCK_WRONG_PASSWORD:-0}" == "1" ]]; then
            echo "wrong password or no key found" >&2
            exit 1
        fi
        echo "{\"id\":\"${MOCK_REPO_ID:-abc123def456}\"}"
        ;;
    backup)
        # Copy staged dir into mock repo store so verify can restore it
        store="${MOCK_REPO_STORE:-}"
        if [[ -n "$store" ]]; then
            rm -rf "${store}/latest"
            mkdir -p "${store}/latest"
            src="${args[${#args[@]}-1]}"
            cp -a "$src" "${store}/latest/"
        fi
        echo "snapshot saved"
        ;;
    check)
        echo "no errors were found"
        ;;
    snapshots)
        echo '[{"id":"snap0001"}]'
        ;;
    restore)
        store="${MOCK_REPO_STORE:-}"
        target=""
        for ((i=0; i<${#args[@]}; i++)); do
            if [[ "${args[$i]}" == "--target" ]]; then
                target="${args[$((i+1))]}"
            fi
        done
        cp -a "${store}/latest/." "$target/"
        ;;
    forget)
        echo "forget+prune ok"
        ;;
    *)
        echo "mock restic: unexpected cmd $cmd" >&2
        exit 1
        ;;
esac
EOF
chmod +x "${BIN}/restic"

export PATH="${BIN}:${PATH}"

# Create synthetic Samsung sources
make_sqlite() {
    local path="$1" table="$2"
    mkdir -p "$(dirname "$path")"
    python3 - "$path" "$table" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute(f"CREATE TABLE {sys.argv[2]} (id INTEGER PRIMARY KEY, name TEXT)")
c.execute(f"INSERT INTO {sys.argv[2]} (name) VALUES ('sample')")
c.commit()
c.close()
PY
}

SNAP_ROOT="${TMP}/bb-snapshots"
CUR_SNAP="$(date +%Y%m%d-%H%M%S)"
SNAP_DIR="${SNAP_ROOT}/${CUR_SNAP}"
mkdir -p "$SNAP_DIR"
make_sqlite "${SNAP_DIR}/catalog.sqlite3" "books"
make_sqlite "${SNAP_DIR}/queue.sqlite3" "jobs"
printf 'AI_ENCRYPTION_KEY=%064x\n' 123456 > "${SNAP_DIR}/.env"
echo "deadbeef" > "${SNAP_DIR}/login.sha256"
echo "PGDMP-fake-dump-for-offline-test" > "${SNAP_DIR}/bookorbit.dump"

JF_DATA="${TMP}/jf-data"
JF_ETC="${TMP}/jf-etc"
mkdir -p "$JF_DATA" "$JF_ETC"
make_sqlite "${JF_DATA}/library.db" "TypedBaseItems"
echo "<xml/>" > "${JF_ETC}/system.xml"

QBT_CFG="${TMP}/qbt-cfg"
QBT_BT="${TMP}/qbt-bt"
mkdir -p "$QBT_CFG" "$QBT_BT"
echo "[Preferences]" > "${QBT_CFG}/qBittorrent.conf"
echo "torrent-bytes" > "${QBT_BT}/sample.torrent"

# 1. stage-samsung.py positive test
STAGE_OK="${TMP}/stage-ok"
expect_ok "stage-samsung positive" python3 "${SCRIPTS}/stage-samsung.py" \
    --dest "$STAGE_OK" \
    --brinabooks-snapshots "$SNAP_ROOT" \
    --jellyfin-data "$JF_DATA" \
    --jellyfin-etc "$JF_ETC" \
    --qbt-config "$QBT_CFG" \
    --qbt-bt-backup "$QBT_BT"

# 2. Stale BrinaBooks snapshot
STALE_ROOT="${TMP}/bb-stale"
mkdir -p "${STALE_ROOT}/20200101-010101"
cp -a "${SNAP_DIR}/." "${STALE_ROOT}/20200101-010101/"
expect_fail "stage-samsung rejects stale BrinaBooks" python3 "${SCRIPTS}/stage-samsung.py" \
    --dest "${TMP}/stage-stale" \
    --brinabooks-snapshots "$STALE_ROOT" \
    --jellyfin-data "$JF_DATA" \
    --jellyfin-etc "$JF_ETC" \
    --qbt-config "$QBT_CFG" \
    --qbt-bt-backup "$QBT_BT"

# 3. Missing BookOrbit dump
NODUMP_ROOT="${TMP}/bb-nodump"
mkdir -p "${NODUMP_ROOT}/${CUR_SNAP}"
cp -a "${SNAP_DIR}/." "${NODUMP_ROOT}/${CUR_SNAP}/"
rm -f "${NODUMP_ROOT}/${CUR_SNAP}/bookorbit.dump"
expect_fail "stage-samsung rejects missing bookorbit.dump" python3 "${SCRIPTS}/stage-samsung.py" \
    --dest "${TMP}/stage-nodump" \
    --brinabooks-snapshots "$NODUMP_ROOT" \
    --jellyfin-data "$JF_DATA" \
    --jellyfin-etc "$JF_ETC" \
    --qbt-config "$QBT_CFG" \
    --qbt-bt-backup "$QBT_BT"

# 4. Corrupt SQLite DB
CORRUPT_ROOT="${TMP}/bb-corrupt"
mkdir -p "${CORRUPT_ROOT}/${CUR_SNAP}"
cp -a "${SNAP_DIR}/." "${CORRUPT_ROOT}/${CUR_SNAP}/"
echo "not a sqlite database" > "${CORRUPT_ROOT}/${CUR_SNAP}/catalog.sqlite3"
expect_fail "stage-samsung rejects corrupt SQLite" python3 "${SCRIPTS}/stage-samsung.py" \
    --dest "${TMP}/stage-corrupt" \
    --brinabooks-snapshots "$CORRUPT_ROOT" \
    --jellyfin-data "$JF_DATA" \
    --jellyfin-etc "$JF_ETC" \
    --qbt-config "$QBT_CFG" \
    --qbt-bt-backup "$QBT_BT"

# 5. stage-surface.py positive + placeholder rejection
SURF_DATA="${TMP}/surf-data"
mkdir -p "$SURF_DATA"
echo "notes" > "${SURF_DATA}/notes.txt"
SURF_LIST="${TMP}/surf-files"
echo "${SURF_DATA}/notes.txt" > "$SURF_LIST"
expect_ok "stage-surface positive" python3 "${SCRIPTS}/stage-surface.py" \
    --dest "${TMP}/stage-surf" \
    --files-list "$SURF_LIST"

SURF_BAD_LIST="${TMP}/surf-files-bad"
echo "/home/CHANGE_ME_SURFACE_USER/.config" > "$SURF_BAD_LIST"
expect_fail "stage-surface rejects CHANGE_ME placeholder" python3 "${SCRIPTS}/stage-surface.py" \
    --dest "${TMP}/stage-surf-bad" \
    --files-list "$SURF_BAD_LIST"

# Prepare env file for preflight + two-city CLI tests
PW_FILE="${TMP}/repo.password"
echo "super-secret-offline-test-password" > "$PW_FILE"
chmod 600 "$PW_FILE"

REPO_ID_FILE="${TMP}/repo.id"
echo "abc123def456" > "$REPO_ID_FILE"
chmod 600 "$REPO_ID_FILE"

ALLOWLIST="${TMP}/samsung-files"
: > "$ALLOWLIST"
EXCLUDE="${STACK_DIR}/config/samsung.exclude"
STATE_DIR="${TMP}/state"
CACHE_DIR="${TMP}/cache"
WORK_DIR="${TMP}/work"
MOUNT_DIR="${TMP}/mount"
LOCK_FILE="${TMP}/two-city.lock"
REPO_STORE="${TMP}/repo-store"
mkdir -p "$STATE_DIR" "$CACHE_DIR" "$WORK_DIR" "$MOUNT_DIR" "$REPO_STORE"

ENV_FILE="${TMP}/backup.env"
cat > "$ENV_FILE" <<EOF
TWO_CITY_ROLE=samsung
RESTIC_REPOSITORY=local:${REPO_STORE}
RESTIC_PASSWORD_FILE=${PW_FILE}
RESTIC_CACHE_DIR=${CACHE_DIR}
TWO_CITY_REPO_ID_FILE=${REPO_ID_FILE}
TWO_CITY_TAG=samsung-essential
TWO_CITY_STATE_DIR=${STATE_DIR}
TWO_CITY_WORK_DIR=${WORK_DIR}
TWO_CITY_FILES_LIST=${ALLOWLIST}
TWO_CITY_EXCLUDE_FILE=${EXCLUDE}
TWO_CITY_DATA_MOUNT=${MOUNT_DIR}
TWO_CITY_EXPECTED_HDD_UUID=4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7
TWO_CITY_LOCK_FILE=${LOCK_FILE}
BRINABOOKS_SNAPSHOTS=${SNAP_ROOT}
JELLYFIN_DATA_DIR=${JF_DATA}
JELLYFIN_ETC_DIR=${JF_ETC}
QBT_CONFIG_DIR=${QBT_CFG}
QBT_BT_BACKUP_DIR=${QBT_BT}
MIN_FREE_MIB=1
MIN_RESTIC_VERSION=0.18.0
EOF
chmod 600 "$ENV_FILE"

export TWO_CITY_ENV_FILE="$ENV_FILE"
export MOCK_REPO_STORE="$REPO_STORE"

# 6. Preflight positive
expect_ok "preflight positive" "${SCRIPTS}/two-city" preflight

# 7. Missing mount
expect_fail "preflight rejects missing mount" env MOCK_MOUNTED=0 "${SCRIPTS}/two-city" preflight

# 8. Wrong UUID
expect_fail "preflight rejects wrong HDD UUID" env MOCK_UUID=wrong-uuid-1234 "${SCRIPTS}/two-city" preflight

# 8b. Empty HDD UUID on samsung role
ENV_NO_UUID="${TMP}/backup-no-uuid.env"
sed 's|TWO_CITY_EXPECTED_HDD_UUID=.*|TWO_CITY_EXPECTED_HDD_UUID=|' "$ENV_FILE" > "$ENV_NO_UUID"
chmod 600 "$ENV_NO_UUID"
expect_fail "preflight rejects empty HDD UUID on samsung role" env TWO_CITY_ENV_FILE="$ENV_NO_UUID" "${SCRIPTS}/two-city" preflight

# 9. Symlinked workdir
ln -s "$WORK_DIR" "${TMP}/work-symlink"
ENV_SYM="${TMP}/backup-sym.env"
sed "s|TWO_CITY_WORK_DIR=${WORK_DIR}|TWO_CITY_WORK_DIR=${TMP}/work-symlink|" "$ENV_FILE" > "$ENV_SYM"
chmod 600 "$ENV_SYM"
expect_fail "preflight rejects symlinked workdir" env TWO_CITY_ENV_FILE="$ENV_SYM" "${SCRIPTS}/two-city" preflight

# 10. Unresolved placeholder in env
ENV_PLACE="${TMP}/backup-place.env"
sed 's|TWO_CITY_TAG=samsung-essential|TWO_CITY_TAG=CHANGE_ME_TAG|' "$ENV_FILE" > "$ENV_PLACE"
chmod 600 "$ENV_PLACE"
expect_fail "preflight rejects CHANGE_ME placeholder" env TWO_CITY_ENV_FILE="$ENV_PLACE" "${SCRIPTS}/two-city" preflight

# 11. Old restic version
expect_fail "preflight rejects restic < 0.18.0" env MOCK_RESTIC_VERSION=0.16.4 "${SCRIPTS}/two-city" preflight

# 12. Retain without verify
expect_fail "retain refuses without prior verify" "${SCRIPTS}/two-city" retain

# 13. Wrong password
expect_fail "status rejects wrong password" env MOCK_WRONG_PASSWORD=1 "${SCRIPTS}/two-city" status

# 14. Repo ID mismatch
expect_fail "status rejects repo ID mismatch" env MOCK_REPO_ID=different-repo-id "${SCRIPTS}/two-city" status

# 15. Full positive lifecycle: init -> backup -> verify -> retain
expect_ok "two-city init" "${SCRIPTS}/two-city" init
expect_ok "two-city backup" "${SCRIPTS}/two-city" backup
expect_ok "two-city verify" "${SCRIPTS}/two-city" verify
expect_ok "two-city retain after passing verify" "${SCRIPTS}/two-city" retain

echo "Summary: ${PASS} passed, ${FAIL} failed"
[[ "$FAIL" -eq 0 ]]
