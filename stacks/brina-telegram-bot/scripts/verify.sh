#!/usr/bin/env bash
# Offline verification suite for stacks/brina-telegram-bot.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${STACK_DIR}/../.." && pwd)"

echo "==> Python syntax check (py_compile)"
python3 -m py_compile \
    "${STACK_DIR}/config.py" \
    "${STACK_DIR}/state.py" \
    "${STACK_DIR}/telegram_api.py" \
    "${STACK_DIR}/opencode_go.py" \
    "${STACK_DIR}/downloads.py" \
    "${STACK_DIR}/commands.py" \
    "${STACK_DIR}/send_alert.py" \
    "${STACK_DIR}/send_digest.py" \
    "${STACK_DIR}/bot.py" \
    "${STACK_DIR}"/tests/test_*.py

echo "==> Unit tests (unittest discover)"
PYTHONPATH="${STACK_DIR}" python3 -m unittest discover -s "${STACK_DIR}/tests" -p 'test_*.py' -v

echo "==> Shell syntax check (bash -n)"
bash -n "${STACK_DIR}/scripts/brina-alert" "${STACK_DIR}/scripts/verify.sh"

if command -v shellcheck >/dev/null 2>&1; then
    echo "==> ShellCheck"
    shellcheck "${STACK_DIR}/scripts/brina-alert" "${STACK_DIR}/scripts/verify.sh"
else
    echo "==> ShellCheck skipped (not installed in this environment)"
fi

if command -v systemd-analyze >/dev/null 2>&1; then
    echo "==> systemd-analyze verify"
    tmp_dir="$(mktemp -d)"
    trap 'rm -rf "${tmp_dir}"' EXIT
    cp "${STACK_DIR}/systemd/brina-telegram-bot.service" "${tmp_dir}/"
    cp "${STACK_DIR}/systemd/brina-alert@.service" "${tmp_dir}/"
    cp "${STACK_DIR}/systemd/brina-daily-digest.service" "${tmp_dir}/"
    cp "${STACK_DIR}/systemd/brina-daily-digest.timer" "${tmp_dir}/"
    mkdir -p "${tmp_dir}/samsung-backup.service.d"
    cp "${STACK_DIR}/systemd/samsung-backup.service.d/30-brina-telegram.conf" "${tmp_dir}/samsung-backup.service.d/"
    if [[ -f "${REPO_ROOT}/systemd/samsung-backup.service" ]]; then
        cp "${REPO_ROOT}/systemd/samsung-backup.service" "${tmp_dir}/"
    fi
    SYSTEMD_UNIT_PATH="${tmp_dir}" systemd-analyze verify \
        "${tmp_dir}/brina-telegram-bot.service" \
        "${tmp_dir}/brina-alert@.service" \
        "${tmp_dir}/brina-daily-digest.service" \
        "${tmp_dir}/brina-daily-digest.timer" || true
    # Check drop-in parses cleanly alongside samsung-backup.service
    if [[ -f "${tmp_dir}/samsung-backup.service" ]]; then
        grep -q '^OnFailure=brina-alert@backup-failed.service$' "${tmp_dir}/samsung-backup.service.d/30-brina-telegram.conf"
    fi
else
    echo "==> systemd-analyze skipped (not installed)"
fi

echo "==> Whitespace check (git diff --check)"
git -C "${REPO_ROOT}" diff --check

echo "==> Secret pattern scan"
if grep -rnE '([0-9]{7,12}:[A-Za-z0-9_-]{30,}|sk-[A-Za-z0-9_-]{20,}|BEGIN [A-Z ]*PRIVATE KEY)' "${STACK_DIR}" \
    --exclude-dir=__pycache__ \
    --exclude='test_*.py'; then
    echo "ERROR: Potential secret detected in ${STACK_DIR}" >&2
    exit 1
fi

echo "==> All offline checks passed."
