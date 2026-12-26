#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
OPT_DIR="/opt/brina-home/glance-beszel"
LIBEXEC_DIR="/usr/local/libexec/brina-home"
ETC_DIR="/etc/brina-home"
DATA_DIR="/var/lib/brina-beszel"
HEALTH_STATE_DIR="/var/lib/brina-health"
HEALTH_PUBLIC_DIR="/run/brina-health/public"
SYSTEMD_DIR="/etc/systemd/system"
TMPFILES_DIR="/etc/tmpfiles.d"

cmd="${1:-}"
shift || true

usage() {
    cat >&2 <<'EOF'
Usage: deploy.sh <command> [options]
Commands:
  preflight [--dry-run]   Check prerequisites without changing system state
  install                 Install stack files, systemd units, tmpfiles, and directories
  verify                  Validate compose config, scripts, and systemd units
  uninstall --keep-data   Remove installed units/files while keeping /var/lib data
EOF
}

cmd_preflight() {
    local dry_run=0
    if [[ "${1:-}" == "--dry-run" ]]; then
        dry_run=1
    fi

    echo "Preflight checks for BRINA Home (dry-run=${dry_run}):"
    for bin in python3 docker systemd-analyze; do
        if command -v "$bin" >/dev/null 2>&1; then
            echo "  [OK] $bin found"
        else
            echo "  [MISSING] $bin" >&2
            return 1
        fi
    done

    if [[ -f "${STACK_DIR}/.env.example" ]]; then
        docker compose --env-file "${STACK_DIR}/.env.example" -f "${STACK_DIR}/compose.yaml" config --quiet
        echo "  [OK] compose.yaml validates with .env.example"
    fi

    if [[ "$dry_run" -eq 0 ]]; then
        "${SCRIPT_DIR}/check-mount.sh" /srv/dados "${EXPECTED_HDD_UUID:-4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7}"
        echo "  [OK] /srv/dados mount and UUID verified"
    fi
}

cmd_install() {
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "deploy: install must run as root" >&2
        exit 1
    fi

    install -d -m 0755 -o root -g root "$OPT_DIR" "$OPT_DIR/glance" "$LIBEXEC_DIR" "$HEALTH_PUBLIC_DIR"
    install -d -m 0700 -o root -g root "$ETC_DIR" "$DATA_DIR" "$HEALTH_STATE_DIR"

    install -m 0644 -o root -g root "${STACK_DIR}/compose.yaml" "${OPT_DIR}/compose.yaml"
    install -m 0644 -o root -g root "${STACK_DIR}/glance/glance.yml" "${OPT_DIR}/glance/glance.yml"
    install -m 0644 -o root -g root "${STACK_DIR}/glance/home.yml" "${OPT_DIR}/glance/home.yml"
    install -m 0644 -o root -g root "${STACK_DIR}/glance/health.js" "${LIBEXEC_DIR}/health.js"
    install -m 0644 -o root -g root "${STACK_DIR}/glance/health.js" "${HEALTH_PUBLIC_DIR}/health.js"

    install -m 0755 -o root -g root "${STACK_DIR}/scripts/check-mount.sh" "${LIBEXEC_DIR}/check-mount.sh"
    install -m 0755 -o root -g root "${STACK_DIR}/scripts/health.py" "${LIBEXEC_DIR}/health.py"

    install -m 0644 -o root -g root "${STACK_DIR}/systemd/brina-ui@.service" "${SYSTEMD_DIR}/brina-ui@.service"
    install -m 0644 -o root -g root "${STACK_DIR}/systemd/brina-beszel-agent.service" "${SYSTEMD_DIR}/brina-beszel-agent.service"
    install -m 0644 -o root -g root "${STACK_DIR}/systemd/brina-health.service" "${SYSTEMD_DIR}/brina-health.service"
    install -m 0644 -o root -g root "${STACK_DIR}/systemd/brina-health.timer" "${SYSTEMD_DIR}/brina-health.timer"
    install -m 0644 -o root -g root "${STACK_DIR}/systemd/brina-health.conf" "${TMPFILES_DIR}/brina-health.conf"

    systemd-tmpfiles --create "${TMPFILES_DIR}/brina-health.conf"
    systemctl daemon-reload

    echo "deploy: installed. Create /etc/brina-home/{compose.env,agent.env,agent.key,agent.token,health.env} before enabling units."
}

cmd_verify() {
    docker compose --env-file "${STACK_DIR}/.env.example" -f "${STACK_DIR}/compose.yaml" config --quiet
    python3 -B -m py_compile "${STACK_DIR}/scripts/health.py"
    bash -n "${STACK_DIR}/scripts/check-mount.sh"
    bash -n "${STACK_DIR}/scripts/install-agent.sh"
    bash -n "${STACK_DIR}/scripts/deploy.sh"
    echo "deploy: verification passed"
}

cmd_uninstall() {
    if [[ "${1:-}" != "--keep-data" ]]; then
        echo "deploy: refusing uninstall without --keep-data" >&2
        exit 2
    fi
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "deploy: uninstall must run as root" >&2
        exit 1
    fi
    rm -f "${SYSTEMD_DIR}/brina-ui@.service" \
          "${SYSTEMD_DIR}/brina-beszel-agent.service" \
          "${SYSTEMD_DIR}/brina-health.service" \
          "${SYSTEMD_DIR}/brina-health.timer" \
          "${TMPFILES_DIR}/brina-health.conf"
    rm -rf "$OPT_DIR" "$LIBEXEC_DIR"
    systemctl daemon-reload
    echo "deploy: uninstalled units and binaries; /var/lib data preserved."
}

case "$cmd" in
    preflight) cmd_preflight "$@" ;;
    install) cmd_install "$@" ;;
    verify) cmd_verify "$@" ;;
    uninstall) cmd_uninstall "$@" ;;
    *) usage; exit 2 ;;
esac
