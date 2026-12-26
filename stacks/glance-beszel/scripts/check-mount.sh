#!/usr/bin/env bash
set -euo pipefail

MOUNT_PATH="${1:-/srv/dados}"
EXPECTED_UUID="${2:-${EXPECTED_HDD_UUID:-4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7}}"
EXPECTED_FSTYPE="${3:-ext4}"

if [[ -z "$MOUNT_PATH" || -z "$EXPECTED_UUID" ]]; then
    echo "check-mount: usage: $0 <mount-path> <expected-uuid> [expected-fstype]" >&2
    exit 2
fi

if [[ -L "$MOUNT_PATH" ]]; then
    echo "check-mount: refusing symlink mount path: $MOUNT_PATH" >&2
    exit 1
fi

if [[ ! -d "$MOUNT_PATH" ]]; then
    echo "check-mount: mount path does not exist or is not a directory: $MOUNT_PATH" >&2
    exit 1
fi

if ! mountpoint -q -- "$MOUNT_PATH"; then
    echo "check-mount: path is not a mount point: $MOUNT_PATH" >&2
    exit 1
fi

actual_fstype="$(findmnt -n -o FSTYPE --target "$MOUNT_PATH" 2>/dev/null || true)"
if [[ "$actual_fstype" != "$EXPECTED_FSTYPE" ]]; then
    echo "check-mount: unexpected fstype for $MOUNT_PATH: got '${actual_fstype}', expected '${EXPECTED_FSTYPE}'" >&2
    exit 1
fi

actual_uuid="$(findmnt -n -o UUID --target "$MOUNT_PATH" 2>/dev/null || true)"
if [[ "$actual_uuid" != "$EXPECTED_UUID" ]]; then
    echo "check-mount: unexpected UUID for $MOUNT_PATH: got '${actual_uuid}', expected '${EXPECTED_UUID}'" >&2
    exit 1
fi

exit 0
