#!/usr/bin/env bash
set -euo pipefail

BESZEL_VERSION="0.21.2"
BESZEL_ARCHIVE="beszel-agent_linux_amd64.tar.gz"
BESZEL_URL="https://github.com/henrygd/beszel/releases/download/v${BESZEL_VERSION}/${BESZEL_ARCHIVE}"
BESZEL_SHA256="0359a4c3b9d800ba865b2be4081c7f0df8ba29a8c5c0ac76e72f490f28496909"
INSTALL_DIR="/usr/local/libexec/brina-home"
INSTALL_BIN="${INSTALL_DIR}/beszel-agent"
DRY_RUN=0

if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=1
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "DRY-RUN: would download ${BESZEL_URL}"
    echo "DRY-RUN: would verify sha256=${BESZEL_SHA256}"
    echo "DRY-RUN: would install binary to ${INSTALL_BIN} (0755 root:root)"
    exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
    echo "install-agent: must run as root" >&2
    exit 1
fi

if ! id -u brina-beszel-agent >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin brina-beszel-agent
fi

tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

curl -fsSL "$BESZEL_URL" -o "${tmp_dir}/${BESZEL_ARCHIVE}"
echo "${BESZEL_SHA256}  ${tmp_dir}/${BESZEL_ARCHIVE}" | sha256sum -c -

tar -xzf "${tmp_dir}/${BESZEL_ARCHIVE}" -C "$tmp_dir" beszel-agent
install -d -m 0755 -o root -g root "$INSTALL_DIR"
install -m 0755 -o root -g root "${tmp_dir}/beszel-agent" "$INSTALL_BIN"

echo "install-agent: installed ${INSTALL_BIN} (v${BESZEL_VERSION})"
