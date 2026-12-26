#!/usr/bin/env bash
# Security tests for stacks/two-city-backup:
#   - two-city-receive rejects shells, scp, rsync, traversal, symlinks, unsafe chars
#   - two-city-receive accepts valid SFTP subsystem request scoped to allowed repo dir
#   - No secrets committed, no wildcard 0.0.0.0 / [::] binds, .gitignore covers secrets
#   - Systemd units have expected hardening directives

set -Eeuo pipefail

STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RECEIVE="${STACK_DIR}/scripts/two-city-receive"
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT

PASS=0
FAIL=0
pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1" >&2; FAIL=$((FAIL + 1)); }

# Mock sftp-server that records args and exits 0
MOCK_SFTP="${TMP}/mock-sftp-server"
cat > "$MOCK_SFTP" <<'EOF'
#!/usr/bin/env bash
echo "MOCK_SFTP $*"
EOF
chmod +x "$MOCK_SFTP"

ALLOWED_REPO="${TMP}/repo-surface"
mkdir -p "$ALLOWED_REPO"
ln -s "$ALLOWED_REPO" "${TMP}/repo-symlink"

# 1. Valid internal-sftp request
out="$(TWO_CITY_ALLOWED_REPO_ROOTS="$ALLOWED_REPO" TWO_CITY_SFTP_SERVER="$MOCK_SFTP" SSH_ORIGINAL_COMMAND="internal-sftp" "$RECEIVE" "$ALLOWED_REPO" 2>&1 || true)"
if [[ "$out" == "MOCK_SFTP -e -d ${ALLOWED_REPO}" ]]; then
    pass "two-city-receive permits internal-sftp scoped to repo dir"
else
    fail "two-city-receive unexpected output: ${out}"
fi

# 2. Reject arbitrary commands & traversal
for bad_cmd in "bash" "sh -c id" "scp -t /tmp" "rsync --server" "internal-sftp; id" "internal-sftp && whoami" "internal-sftp ../etc"; do
    if TWO_CITY_ALLOWED_REPO_ROOTS="$ALLOWED_REPO" TWO_CITY_SFTP_SERVER="$MOCK_SFTP" SSH_ORIGINAL_COMMAND="$bad_cmd" "$RECEIVE" "$ALLOWED_REPO" >/dev/null 2>&1; then
        fail "two-city-receive unexpectedly allowed: ${bad_cmd}"
    else
        pass "two-city-receive rejects: ${bad_cmd}"
    fi
done

# 3. Reject symlink repo & unsanctioned repo path
if TWO_CITY_ALLOWED_REPO_ROOTS="${TMP}/repo-symlink" TWO_CITY_SFTP_SERVER="$MOCK_SFTP" SSH_ORIGINAL_COMMAND="internal-sftp" "$RECEIVE" "${TMP}/repo-symlink" >/dev/null 2>&1; then
    fail "two-city-receive unexpectedly allowed symlink repo"
else
    pass "two-city-receive rejects symlink repo"
fi

if TWO_CITY_SFTP_SERVER="$MOCK_SFTP" SSH_ORIGINAL_COMMAND="internal-sftp" "$RECEIVE" "/tmp/evil" >/dev/null 2>&1; then
    fail "two-city-receive unexpectedly allowed unsanctioned repo path"
else
    pass "two-city-receive rejects unsanctioned repo path"
fi

# 4. No wildcard binds in socket template
if grep -qE 'ListenStream=(0\.0\.0\.0|\[::\]|:?[0-9]+$)' "${STACK_DIR}/systemd/two-city-sftp.socket.in"; then
    fail "two-city-sftp.socket.in contains wildcard bind"
else
    pass "two-city-sftp.socket.in has no wildcard bind"
fi

# 5. Check systemd hardening directives
for unit in "${STACK_DIR}/systemd/two-city@.service" "${STACK_DIR}/systemd/two-city-sftp@.service.in"; do
    for directive in "NoNewPrivileges=yes" "PrivateTmp=yes" "ProtectSystem=strict" "PrivateDevices=yes"; do
        if grep -qF "$directive" "$unit"; then
            pass "$(basename "$unit") has ${directive}"
        else
            fail "$(basename "$unit") missing ${directive}"
        fi
    done
done

# 6. Check .gitignore covers sensitive files
for pat in "repository.password" "repository.id" "id_ed25519" "known_hosts" "*.env"; do
    if grep -qF "$pat" "${STACK_DIR}/.gitignore"; then
        pass ".gitignore covers ${pat}"
    else
        fail ".gitignore missing ${pat}"
    fi
done

# 7. Ensure no real private keys or obvious tokens exist in tracked stack files
if grep -rnE 'BEGIN (OPENSSH|RSA|EC) PRIVATE KEY|AI_ENCRYPTION_KEY=[0-9a-fA-F]{64}' "${STACK_DIR}" --exclude='test-*.sh' >/dev/null 2>&1; then
    fail "potential real secret detected in ${STACK_DIR}"
else
    pass "zero real private keys or encryption keys in stack"
fi

echo "Summary: ${PASS} passed, ${FAIL} failed"
[[ "$FAIL" -eq 0 ]]
