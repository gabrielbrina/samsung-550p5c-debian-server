#!/usr/bin/env bash
# Build a Debian 13 (trixie) headless SSH installer overlay (extra.cpio.gz + grub.cfg)
# Safe for Debian 13 usrmerge (usr/lib/firmware only — NEVER creates a top-level lib/ directory).
set -euo pipefail

OUT_DIR="${1:-./out}"
INSTALLER_PASSWORD="${INSTALLER_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_hex(8))')}"
HOSTNAME_VAL="${HOSTNAME_VAL:-samsung-server}"

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR/netboot" "$OUT_DIR/fw/root" "$OUT_DIR/extra/usr/lib/firmware"

echo "[1/5] Downloading Debian 13 (trixie) netboot.tar.gz..."
curl -fL https://deb.debian.org/debian/dists/trixie/main/installer-amd64/current/images/netboot/netboot.tar.gz \
  -o "$OUT_DIR/netboot.tar.gz"
tar -xzf "$OUT_DIR/netboot.tar.gz" -C "$OUT_DIR/netboot"

echo "[2/5] Downloading official firmware-realtek (for r8169 Ethernet)..."
PKG=$(curl -fsSL https://deb.debian.org/debian/pool/non-free-firmware/f/firmware-nonfree/ \
  | grep -oE 'firmware-realtek_[^"]+all\.deb' | sort -V | tail -n 1)
curl -fsSL "https://deb.debian.org/debian/pool/non-free-firmware/f/firmware-nonfree/$PKG" \
  -o "$OUT_DIR/fw/fw.deb"
(cd "$OUT_DIR/fw" && ar x fw.deb && tar -xf data.tar.* -C root)

# CRITICAL: Copy ONLY to usr/lib/firmware/ (never lib/ — preserves Debian 13 usrmerge symlink!)
cp -a "$OUT_DIR/fw/root/usr/lib/firmware/rtl_nic" "$OUT_DIR/extra/usr/lib/firmware/"

echo "[3/5] Generating preseed.cfg for automatic network-console SSH..."
cat > "$OUT_DIR/extra/preseed.cfg" << EOF
d-i debian-installer/language string en
d-i debian-installer/country string BR
d-i debian-installer/locale string en_US.UTF-8
d-i keyboard-configuration/xkb-keymap select us
d-i hw-detect/load_firmware boolean false
d-i netcfg/choose_interface select auto
d-i netcfg/dhcp_timeout string 30
d-i netcfg/get_hostname string ${HOSTNAME_VAL}
d-i netcfg/get_domain string local
d-i mirror/country string manual
d-i mirror/http/hostname string deb.debian.org
d-i mirror/http/directory string /debian
d-i mirror/http/proxy string
d-i anna/choose_modules string network-console
d-i network-console/password password ${INSTALLER_PASSWORD}
d-i network-console/password-again password ${INSTALLER_PASSWORD}
EOF

echo "[4/5] Packing extra.cpio.gz (newc format) and validating against usrmerge symlinks..."
(cd "$OUT_DIR/extra" && find . | sed 's|^\./||' | grep -v '^\.$' | cpio -H newc -o --quiet | gzip -9 > ../extra.cpio.gz)

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
"$SCRIPT_DIR/validate-initramfs.sh" \
  "$OUT_DIR/netboot/debian-installer/amd64/initrd.gz" \
  "$OUT_DIR/extra.cpio.gz"

echo "[5/5] Writing conditional E:\\boot\\grub\\grub.cfg with stopwatch fallbacks..."
cat > "$OUT_DIR/grub.cfg" << 'GRUB'
set di=/debian-installer/amd64

if search --no-floppy --set=root --file $di/linux; then
    if linux $di/linux priority=critical locale=en_US.UTF-8 keymap=us DEBIAN_FRONTEND=text ---; then
        if initrd $di/initrd.gz $di/extra.cpio.gz; then
            boot
            sleep 80
        else
            sleep 60
        fi
    else
        sleep 40
    fi
else
    sleep 20
fi

reboot
GRUB

echo ""
echo "Done! Artifacts in $OUT_DIR:"
echo "  - Copy $OUT_DIR/netboot/debian-installer/amd64/* -> USB:\\debian-installer\\amd64\\"
echo "  - Copy $OUT_DIR/extra.cpio.gz                    -> USB:\\debian-installer\\amd64\\extra.cpio.gz"
echo "  - Copy $OUT_DIR/grub.cfg                         -> USB:\\boot\\grub\\grub.cfg"
echo "  - Temporary installer SSH password: ${INSTALLER_PASSWORD}"
