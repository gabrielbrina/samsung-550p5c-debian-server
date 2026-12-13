#!/usr/bin/env bash
# Validate that an overlay CPIO archive does NOT collide with usrmerge symlinks
# (bin, sbin, lib, lib64) in the base Debian initrd.gz.
set -euo pipefail

BASE_INITRD="${1:?Usage: $0 <base-initrd.gz> <overlay.cpio.gz>}"
OVERLAY_CPIO="${2:?Usage: $0 <base-initrd.gz> <overlay.cpio.gz>}"

BASE_SYMLINKS=$(zcat "$BASE_INITRD" | cpio -tv --quiet 2>/dev/null | awk '$1 ~ /^l/ && $9 ~ /^(bin|sbin|lib|lib64)$/ {print $9}')

if [ -z "$BASE_SYMLINKS" ]; then
    echo "OK: Base initrd has no top-level usrmerge symlinks."
    exit 0
fi

FAIL=0
for sym in $BASE_SYMLINKS; do
    if zcat "$OVERLAY_CPIO" | cpio -tv --quiet 2>/dev/null | awk -v s="$sym" '$1 ~ /^d/ && ($9 == s || $9 == "./"s) {found=1} END {exit !found}'; then
        echo "ERROR: Overlay CPIO contains a real directory '$sym/' which will OVERWRITE the '$sym' symlink in base initrd!"
        FAIL=1
    fi
done

if [ "$FAIL" -ne 0 ]; then
    echo "Validation FAILED. Move files under usr/$sym/ instead."
    exit 1
fi

echo "OK: Overlay CPIO preserves all base initrd usrmerge symlinks ($BASE_SYMLINKS)."
