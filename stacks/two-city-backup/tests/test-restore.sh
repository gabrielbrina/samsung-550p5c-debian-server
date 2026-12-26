#!/usr/bin/env bash
# Offline tests for verify-restore.py (positive + negative cases).

set -Eeuo pipefail

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERIFY="${STACK_DIR}/scripts/verify-restore.py"
STAGE_SAMSUNG="${STACK_DIR}/scripts/stage-samsung.py"
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT

# Offline mock pg_restore so tests are deterministic regardless of host postgres version.
BIN="${TMP}/bin"
mkdir -p "$BIN"
cat > "${BIN}/pg_restore" <<'EOF'
#!/usr/bin/env bash
file="${@: -1}"
[[ -f "$file" ]] && head -c 6 "$file" | grep -q '^PGDMP-'
EOF
chmod +x "${BIN}/pg_restore"
export PATH="${BIN}:${PATH}"

PASS=0
FAIL=0

pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1" >&2; FAIL=$((FAIL + 1)); }

expect_ok() {
    local label="$1"; shift
    if "$@" >/dev/null 2>&1; then pass "$label"; else fail "$label"; fi
}

expect_fail() {
    local label="$1"; shift
    if "$@" >/dev/null 2>&1; then fail "$label"; else pass "$label"; fi
}

make_sqlite() {
    python3 - "$1" "$2" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute(f"CREATE TABLE {sys.argv[2]} (id INTEGER PRIMARY KEY, v TEXT)")
c.execute(f"INSERT INTO {sys.argv[2]} (v) VALUES ('ok')")
c.commit()
c.close()
PY
}

# Build valid staged Samsung sample
SNAP_ROOT="${TMP}/bb"
CUR="$(date +%Y%m%d-%H%M%S)"
mkdir -p "${SNAP_ROOT}/${CUR}" "${TMP}/jf-data" "${TMP}/jf-etc" "${TMP}/qbt-cfg" "${TMP}/qbt-bt"
make_sqlite "${SNAP_ROOT}/${CUR}/catalog.sqlite3" "books"
make_sqlite "${SNAP_ROOT}/${CUR}/queue.sqlite3" "jobs"
printf 'AI_ENCRYPTION_KEY=%064x\n' 999 > "${SNAP_ROOT}/${CUR}/.env"
echo "hash" > "${SNAP_ROOT}/${CUR}/login.sha256"
echo "PGDMP-sample" > "${SNAP_ROOT}/${CUR}/bookorbit.dump"
make_sqlite "${TMP}/jf-data/library.db" "items"
echo "<xml/>" > "${TMP}/jf-etc/system.xml"
echo "cfg" > "${TMP}/qbt-cfg/qBittorrent.conf"
echo "tor" > "${TMP}/qbt-bt/test.torrent"

GOOD="${TMP}/good"
python3 "$STAGE_SAMSUNG" \
    --dest "$GOOD" \
    --brinabooks-snapshots "$SNAP_ROOT" \
    --jellyfin-data "${TMP}/jf-data" \
    --jellyfin-etc "${TMP}/jf-etc" \
    --qbt-config "${TMP}/qbt-cfg" \
    --qbt-bt-backup "${TMP}/qbt-bt" >/dev/null

# 1. Valid Samsung sample
STATUS_OK="${TMP}/status-ok.json"
expect_ok "verify-restore valid samsung sample" python3 "$VERIFY" --root "$GOOD" --role samsung --status-file "$STATUS_OK" --snapshot-id snap1

# 2. Tampered file (SHA-256 mismatch)
BAD_HASH="${TMP}/bad-hash"
cp -a "$GOOD" "$BAD_HASH"
echo "tampered" >> "${BAD_HASH}/brinabooks/login.sha256"
expect_fail "verify-restore rejects SHA-256 mismatch" python3 "$VERIFY" --root "$BAD_HASH" --role samsung

# 3. Missing sample file
BAD_MISSING="${TMP}/bad-missing"
cp -a "$GOOD" "$BAD_MISSING"
rm -f "${BAD_MISSING}/brinabooks/bookorbit.dump"
expect_fail "verify-restore rejects missing bookorbit.dump" python3 "$VERIFY" --root "$BAD_MISSING" --role samsung

# 4. Corrupt SQLite (with updated checksum to isolate SQLite check)
BAD_SQL="${TMP}/bad-sql"
cp -a "$GOOD" "$BAD_SQL"
echo "corrupt-bytes" > "${BAD_SQL}/brinabooks/catalog.sqlite3"
python3 - "$BAD_SQL" <<'PY'
import hashlib
from pathlib import Path
import sys
root = Path(sys.argv[1])
lines = []
for p in sorted(root.rglob("*")):
    if p.is_file() and p.name != "SHA256SUMS":
        lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}")
(root / "SHA256SUMS").write_text("\n".join(lines) + "\n")
PY
expect_fail "verify-restore rejects corrupt SQLite even with matching checksum" python3 "$VERIFY" --root "$BAD_SQL" --role samsung

# 5. Symlink inside restored tree
BAD_SYM="${TMP}/bad-sym"
cp -a "$GOOD" "$BAD_SYM"
ln -s /etc/hosts "${BAD_SYM}/evil-link"
expect_fail "verify-restore rejects symlinks" python3 "$VERIFY" --root "$BAD_SYM" --role samsung

# 6. Path traversal in SHA256SUMS
BAD_TRAV="${TMP}/bad-trav"
cp -a "$GOOD" "$BAD_TRAV"
echo "0000000000000000000000000000000000000000000000000000000000000000  ../etc/passwd" >> "${BAD_TRAV}/SHA256SUMS"
expect_fail "verify-restore rejects path traversal in SHA256SUMS" python3 "$VERIFY" --root "$BAD_TRAV" --role samsung

echo "Summary: ${PASS} passed, ${FAIL} failed"
[[ "$FAIL" -eq 0 ]]
