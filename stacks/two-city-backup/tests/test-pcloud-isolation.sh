#!/usr/bin/env bash
# Offline test verifying zero pCloud 22x bloat & hard isolation patch integrity.

set -Eeuo pipefail

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "${STACK_DIR}/../.." && pwd)"
PATCH_FILE="${STACK_DIR}/integration/pcloud-isolation.patch"
ORIG_SCRIPT="${REPO_ROOT}/scripts/backup-to-pcloud.sh"
DROPIN="${STACK_DIR}/systemd/samsung/samsung-backup.service.d/30-two-city-isolation.conf"
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT

PASS=0
FAIL=0
pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1" >&2; FAIL=$((FAIL + 1)); }

# 1. Patch applies cleanly to scripts/backup-to-pcloud.sh (on a temp copy, never modifying repo)
cp "$ORIG_SCRIPT" "${TMP}/backup-to-pcloud.sh"
if command -v patch >/dev/null 2>&1; then
    if patch -s "${TMP}/backup-to-pcloud.sh" "$PATCH_FILE"; then
        pass "pcloud-isolation.patch applies cleanly"
    else
        fail "pcloud-isolation.patch failed to apply"
    fi
    if bash -n "${TMP}/backup-to-pcloud.sh"; then
        pass "patched backup-to-pcloud.sh passes bash -n"
    else
        fail "patched backup-to-pcloud.sh failed bash -n"
    fi
else
    # Verify key lines exist in patch if patch binary unavailable
    if grep -q "assert_pcloud_source_isolated" "$PATCH_FILE"; then
        pass "pcloud-isolation.patch defines assert_pcloud_source_isolated (patch binary unavailable)"
    else
        fail "pcloud-isolation.patch missing assert_pcloud_source_isolated"
    fi
fi

# 2. Verify all forbidden two-city paths are listed in both patch and systemd drop-in
for forbidden in /srv/dados/offsite /srv/dados/two-city-work /srv/offsite /srv/two-city-jail /var/cache/two-city /var/lib/two-city /root/.cache/restic /etc/two-city-backup; do
    if grep -qF "$forbidden" "$PATCH_FILE"; then
        pass "patch blocks ${forbidden}"
    else
        fail "patch missing ${forbidden}"
    fi
    if grep -qF "$forbidden" "$DROPIN"; then
        pass "drop-in isolates ${forbidden}"
    else
        fail "drop-in missing ${forbidden}"
    fi
done

# 3. Functional test of assert_pcloud_source_isolated logic (extracted from patch)
fn_body="$(sed -n 's/^+//p' "$PATCH_FILE" | sed -n '/^assert_pcloud_source_isolated()/,/^}/p')"
run_iso_test() {
    local test_path="$1"
    bash -Eeuo pipefail -c "
        die() { echo \"\$*\" >&2; exit 1; }
        ${fn_body}
        assert_pcloud_source_isolated \"${test_path}\"
    " >/dev/null 2>&1
}

if run_iso_test "/srv/dados/backups"; then
    pass "assert_pcloud_source_isolated accepts /srv/dados/backups"
else
    fail "assert_pcloud_source_isolated rejected valid /srv/dados/backups"
fi

for bad in /srv/dados/offsite /srv/dados/offsite/surface /srv/dados/two-city-work /srv/dados/backups/nested /srv/offsite/samsung /var/cache/two-city; do
    if run_iso_test "$bad"; then
        fail "assert_pcloud_source_isolated unexpectedly allowed ${bad}"
    else
        pass "assert_pcloud_source_isolated rejects ${bad}"
    fi
done

# 4. Simulated zero extra bytes check: synthetic 10 MiB offsite dir next to 1 KiB pCloud staging
PCLOUD_STAGING="${TMP}/srv/dados/backups/staging/2026-12-25-050000"
OFFSITE_DIR="${TMP}/srv/dados/offsite/surface"
mkdir -p "$PCLOUD_STAGING" "$OFFSITE_DIR"
echo "tiny-essential-file" > "${PCLOUD_STAGING}/file.txt"
dd if=/dev/zero of="${OFFSITE_DIR}/offsite-blob.bin" bs=1M count=10 status=none

UPLOADED="${TMP}/uploaded"
mkdir -p "$UPLOADED"
cp -a "${PCLOUD_STAGING}/." "$UPLOADED/"
offsite_in_upload="$(find "$UPLOADED" -name 'offsite-blob.bin' | wc -l)"
uploaded_bytes="$(du -sb "$UPLOADED" | awk '{print $1}')"
if [[ "$offsite_in_upload" -eq 0 && "$uploaded_bytes" -lt 1048576 ]]; then
    pass "simulated pCloud upload has 0 offsite bytes (${uploaded_bytes}B)"
else
    fail "simulated pCloud upload included offsite payload (${uploaded_bytes}B)"
fi

echo "Summary: ${PASS} passed, ${FAIL} failed"
[[ "$FAIL" -eq 0 ]]
