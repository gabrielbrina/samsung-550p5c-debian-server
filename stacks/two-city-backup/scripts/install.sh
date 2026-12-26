#!/usr/bin/env bash
# Installer for two-city encrypted restic cross-backup (Samsung <-> Surface Pro 4).
# Usage: sudo ./install.sh {samsung|surface} {--prepare|--install|--rollback}
#
# Invariants:
#   - NEVER auto-initializes restic repositories.
#   - NEVER auto-enables systemd timers.
#   - Refuses to overwrite existing secrets in /etc/two-city-backup/.
#   - Renders templates ONLY when placeholders are safe to prepare; requires manual secret fill before enable.

set -Eeuo pipefail
umask 0077

ROLE="${1:-}"
ACTION="${2:-}"
STACK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die() {
    echo "[two-city-install] ERROR: $*" >&2
    exit 1
}

log() {
    echo "[two-city-install] $*"
}

case "$ROLE" in
    samsung|surface) ;;
    *) die "Usage: $0 {samsung|surface} {--prepare|--install|--rollback}" ;;
esac

case "$ACTION" in
    --prepare|--install|--rollback) ;;
    *) die "Usage: $0 {samsung|surface} {--prepare|--install|--rollback}" ;;
esac

[[ "$(id -u)" -eq 0 ]] || die "Must run as root."

prepare() {
    log "Preparing directories and config templates for role=${ROLE}..."
    install -d -m 700 -o root -g root /etc/two-city-backup /var/lib/two-city /var/cache/two-city /var/log/two-city
    install -d -m 755 -o root -g root /etc/ssh/two-city

    if [[ "$ROLE" == "samsung" ]]; then
        mountpoint -q /srv/dados || die "/srv/dados is not mounted. Refusing to create work/offsite dirs on OS SSD."
        install -d -m 700 -o root -g root /srv/dados/two-city-work
        install -d -m 700 -o restic-surface -g restic-surface /srv/dados/offsite/surface 2>/dev/null \
            || log "NOTE: Create system user 'restic-surface' before chowning /srv/dados/offsite/surface."
    else
        install -d -m 700 -o restic-samsung -g restic-samsung /srv/offsite/samsung 2>/dev/null \
            || log "NOTE: Create system user 'restic-samsung' before chowning /srv/offsite/samsung."
    fi

    # Copy templates ONLY if target does not already exist (never overwrite real secrets)
    copy_if_missing() {
        local src="$1" dst="$2" mode="$3"
        if [[ ! -e "$dst" ]]; then
            install -m "$mode" -o root -g root "$src" "$dst"
            log "Created template: ${dst}"
        else
            log "Keeping existing: ${dst}"
        fi
    }

    copy_if_missing "${STACK_DIR}/.env.example" /etc/two-city-backup/backup.env 600
    copy_if_missing "${STACK_DIR}/config/${ROLE}-files.example" /etc/two-city-backup/files 600
    copy_if_missing "${STACK_DIR}/config/${ROLE}.exclude" /etc/two-city-backup/exclude 600
    copy_if_missing "${STACK_DIR}/config/ssh_config.example" /etc/two-city-backup/ssh_config 600
    copy_if_missing "${STACK_DIR}/config/sshd_config.example" /etc/two-city-backup/sshd_config 600
    copy_if_missing "${STACK_DIR}/config/authorized_keys.example" /etc/ssh/two-city/authorized_keys 644

    log "Prepare complete. Edit /etc/two-city-backup/* and remove all CHANGE_ME_* placeholders before --install."
}

install_units() {
    log "Installing scripts and systemd units for role=${ROLE} (NOT enabling timers or initing repo)..."

    install -m 755 -o root -g root "${STACK_DIR}/scripts/two-city" /usr/local/sbin/two-city
    install -m 755 -o root -g root "${STACK_DIR}/scripts/two-city-preflight" /usr/local/sbin/two-city-preflight
    install -m 755 -o root -g root "${STACK_DIR}/scripts/two-city-receive" /usr/local/sbin/two-city-receive
    install -m 755 -o root -g root "${STACK_DIR}/scripts/stage-samsung.py" /usr/local/sbin/stage-samsung.py
    install -m 755 -o root -g root "${STACK_DIR}/scripts/stage-surface.py" /usr/local/sbin/stage-surface.py
    install -m 755 -o root -g root "${STACK_DIR}/scripts/verify-restore.py" /usr/local/sbin/verify-restore.py

    install -m 644 -o root -g root "${STACK_DIR}/systemd/two-city@.service" /etc/systemd/system/two-city@.service
    install -m 644 -o root -g root "${STACK_DIR}/systemd/${ROLE}/two-city-backup.timer" /etc/systemd/system/two-city-backup.timer
    install -m 644 -o root -g root "${STACK_DIR}/systemd/${ROLE}/two-city-verify.timer" /etc/systemd/system/two-city-verify.timer
    install -m 644 -o root -g root "${STACK_DIR}/systemd/${ROLE}/two-city-retain.timer" /etc/systemd/system/two-city-retain.timer

    if [[ "$ROLE" == "samsung" ]]; then
        install -d -m 755 /etc/systemd/system/two-city@.service.d \
            /etc/systemd/system/two-city-sftp.socket.d \
            /etc/systemd/system/two-city-sftp@.service.d \
            /etc/systemd/system/samsung-backup.service.d
        install -m 644 -o root -g root "${STACK_DIR}/systemd/samsung/two-city@.service.d/20-dados.conf" \
            /etc/systemd/system/two-city@.service.d/20-dados.conf
        install -m 644 -o root -g root "${STACK_DIR}/systemd/samsung/two-city-sftp.socket.d/20-dados.conf" \
            /etc/systemd/system/two-city-sftp.socket.d/20-dados.conf
        install -m 644 -o root -g root "${STACK_DIR}/systemd/samsung/two-city-sftp@.service.d/20-dados.conf" \
            /etc/systemd/system/two-city-sftp@.service.d/20-dados.conf
        install -m 644 -o root -g root "${STACK_DIR}/systemd/samsung/samsung-backup.service.d/30-two-city-isolation.conf" \
            /etc/systemd/system/samsung-backup.service.d/30-two-city-isolation.conf
    fi

    # Render socket/service templates ONLY if local Tailscale IPv4 is configured in backup.env
    if [[ -f /etc/two-city-backup/backup.env ]]; then
        # shellcheck source=/dev/null
        source /etc/two-city-backup/backup.env
        if [[ -n "${TWO_CITY_LOCAL_TS_IPV4:-}" && "$TWO_CITY_LOCAL_TS_IPV4" != *"CHANGE_ME"* ]]; then
            local port="${TWO_CITY_SFTP_PORT:-2222}"
            local repo_dir="${TWO_CITY_INCOMING_REPO_DIR:-/srv/offsite/samsung}"
            sed -e "s/CHANGE_ME_LOCAL_TAILSCALE_IPV4/${TWO_CITY_LOCAL_TS_IPV4}/g" \
                -e "s/2222/${port}/g" \
                "${STACK_DIR}/systemd/two-city-sftp.socket.in" > /etc/systemd/system/two-city-sftp.socket
            chmod 644 /etc/systemd/system/two-city-sftp.socket
            sed -e "s|CHANGE_ME_INCOMING_REPO_DIR|${repo_dir}|g" \
                "${STACK_DIR}/systemd/two-city-sftp@.service.in" > /etc/systemd/system/two-city-sftp@.service
            chmod 644 /etc/systemd/system/two-city-sftp@.service
        else
            log "NOTE: TWO_CITY_LOCAL_TS_IPV4 not set yet; skipped rendering two-city-sftp.socket/@.service."
        fi
    fi

    systemctl daemon-reload
    log "Install complete. Timers are NOT enabled. Run 'two-city preflight' -> 'two-city init' -> manual backup + verify first."
}

rollback() {
    log "Rolling back two-city units and scripts for role=${ROLE} (preserving repos, passwords, and state)..."
    systemctl disable --now two-city-backup.timer two-city-verify.timer two-city-retain.timer 2>/dev/null || true
    systemctl stop 'two-city@backup.service' 'two-city@verify.service' 'two-city@retain.service' 2>/dev/null || true
    systemctl disable --now two-city-sftp.socket 2>/dev/null || true
    systemctl stop 'two-city-sftp@*.service' 2>/dev/null || true

    rm -f /etc/systemd/system/two-city@.service \
          /etc/systemd/system/two-city-sftp.socket \
          /etc/systemd/system/two-city-sftp@.service \
          /etc/systemd/system/two-city-backup.timer \
          /etc/systemd/system/two-city-verify.timer \
          /etc/systemd/system/two-city-retain.timer

    if [[ "$ROLE" == "samsung" ]]; then
        rm -f /etc/systemd/system/two-city@.service.d/20-dados.conf \
              /etc/systemd/system/two-city-sftp.socket.d/20-dados.conf \
              /etc/systemd/system/two-city-sftp@.service.d/20-dados.conf \
              /etc/systemd/system/samsung-backup.service.d/30-two-city-isolation.conf
    fi

    rm -f /usr/local/sbin/two-city \
          /usr/local/sbin/two-city-preflight \
          /usr/local/sbin/two-city-receive \
          /usr/local/sbin/stage-samsung.py \
          /usr/local/sbin/stage-surface.py \
          /usr/local/sbin/verify-restore.py

    systemctl daemon-reload
    log "Rollback complete. Repositories, passwords, and recovery records were preserved."
}

case "$ACTION" in
    --prepare) prepare ;;
    --install) install_units ;;
    --rollback) rollback ;;
esac
