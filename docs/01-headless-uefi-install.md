# 01 — Headless Debian 13 Installation on a Broken-Screen UEFI Laptop

## The Problem

The Samsung NP550P5C (2012) has:
- A completely unreadable broken internal LCD panel.
- External VGA/HDMI outputs that **stay blank during BIOS, POST, WinRE, and GRUB** as long as the internal LCD ribbon cable remains connected.
- **UEFI + Secure Boot** enabled (`P03ABI` firmware, 2012) and working Windows 10 with OpenSSH access.

Goal: Boot the official **Debian 13 (`trixie`)** installer into **`network-console` (SSH)** **without opening the laptop or seeing the BIOS**, while keeping Windows 10 untouched as an automatic fallback if anything fails.

---

## Step 1 — One-Shot UEFI Boot from Windows (`bcdedit`)

Because Windows 10 is already installed in UEFI mode, you can register a temporary boot entry pointing to a GPT/FAT32 USB drive (`E:`) and trigger it **once** using `bootsequence` (`BootNext` in UEFI):

```cmd
bcdedit /copy {bootmgr} /d "Debian 13 SSH Installer"
:: Note the returned {GUID}, then:
bcdedit /set {GUID} device partition=E:
bcdedit /set {GUID} path \debian-installer\amd64\bootnetx64.efi
bcdedit /set {fwbootmgr} bootsequence {GUID}
shutdown /r /t 2
```

**Why this is safe:** UEFI consumes `BootNext` (`bootsequence`) before transferring control. If the USB fails to boot or hangs, a simple power-cycle automatically boots straight back into Windows 10.

---

## Step 2 — The Debian 13 `netboot` Trap & Blind Stopwatch Debugging

### What happened on the first try
After copying Debian 13 `netboot.tar.gz` to `E:\debian-installer\amd64\` and editing `E:\debian-installer\amd64\grub\grub.cfg`, the laptop booted the USB (Windows did not start), the broken screen lit up, and nothing appeared on the network.

### Root Cause #1: Two `grub.cfg` files
In Debian 13 (`trixie`) `netboot.tar.gz`, `grubx64.efi` (`grubnetx64-installer.efi`) first loads:
```text
/debian-installer/amd64/grub/x86_64-efi/grub.cfg
```
That 215-byte file ends with:
```grub
source /boot/grub/grub.cfg
```
Because `E:\boot\grub\grub.cfg` did not exist, GRUB dropped silently to a `grub>` prompt!

### Verifying GRUB & Secure Boot Blindly (The 20s / 60s Stopwatch Test)
Without a working screen, how do you prove whether UEFI Secure Boot accepted Debian 13's dual-signed `shim` (`bootnetx64.efi`) and which `grub.cfg` GRUB loaded?

Place two minimal configs on the USB:
- `E:\boot\grub\grub.cfg`:
  ```grub
  sleep 20
  reboot
  ```
- `E:\debian-installer\amd64\grub\grub.cfg`:
  ```grub
  sleep 60
  reboot
  ```

Trigger the one-shot `bootsequence`, reboot, and time when Windows SSH comes back online:
- **Observed result:** SSH went down at `t=0s` and Windows came back up at **`t=40s`** (~20s GRUB sleep + ~20s Windows boot)!
- **Proven with 100% certainty:**
  1. 2012 Samsung UEFI + Secure Boot accepts Debian 13.8's dual-signed `bootnetx64.efi` + `grubx64.efi`.
  2. GRUB executes `E:\boot\grub\grub.cfg`.
  3. `BootNext` cleanly falls back to Windows on reboot.

---

## Step 3 — Building a Clean `extra.cpio.gz` with Realtek Firmware + `preseed.cfg`

### Root Cause #2: Two Classic Debian 13 `d-i` Traps We Uncovered

1. **`auto=true` without `url=`:** Passing `auto=true` on the kernel command line without a remote `url=...` causes `auto-install` to pause and prompt for a preseed URL — even when `/preseed.cfg` is already embedded inside the initrd! Fix: omit `auto=true` and pass `priority=critical locale=en_US.UTF-8 keymap=us DEBIAN_FRONTEND=text ---` instead (Debian's `S30initrd-preseed` loads `/preseed.cfg` automatically).
2. **Debian 13 `usrmerge` `/lib -> usr/lib` symlink collision in `initramfs`:** In Debian 13 (`trixie`), the official `netboot` `initrd.gz` has `lrwxrwxrwx lib -> usr/lib`. If your overlay `extra.cpio.gz` contains a real directory `lib/` (e.g., `lib/firmware/rtl_nic`), Linux 6.12's `clean_path()` in `init/initramfs.c` deletes the `lib -> usr/lib` symlink and replaces it with an empty `lib/` directory, immediately breaking `/lib/preseed/preseed.sh` and shared libraries at boot! **Fix:** place firmware **only** under `usr/lib/firmware/rtl_nic/` — never create a top-level `lib/` entry in your overlay CPIO.

### Build script (run on Linux workstation)

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. Download Debian 13 netboot + firmware-realtek
curl -fL https://deb.debian.org/debian/dists/trixie/main/installer-amd64/current/images/netboot/netboot.tar.gz -o netboot.tar.gz
mkdir -p netboot fw/root out/extra/usr/lib/firmware
tar -xzf netboot.tar.gz -C netboot

PKG=$(curl -fsSL https://deb.debian.org/debian/pool/non-free-firmware/f/firmware-nonfree/ \
  | grep -oE 'firmware-realtek_[^"]+all\.deb' | sort -V | tail -n 1)
curl -fsSL "https://deb.debian.org/debian/pool/non-free-firmware/f/firmware-nonfree/$PKG" -o fw/fw.deb
(cd fw && ar x fw.deb && tar -xf data.tar.* -C root)

# IMPORTANT: Only usr/lib/firmware (NEVER lib/ — preserves Debian 13 usrmerge symlink!)
cp -a fw/root/usr/lib/firmware/rtl_nic out/extra/usr/lib/firmware/

# 2. Create preseed.cfg for automatic DHCP + network-console SSH
cat > out/extra/preseed.cfg << 'EOF'
d-i debian-installer/language string en
d-i debian-installer/country string BR
d-i debian-installer/locale string en_US.UTF-8
d-i keyboard-configuration/xkb-keymap select us
d-i hw-detect/load_firmware boolean false
d-i netcfg/choose_interface select auto
d-i netcfg/dhcp_timeout string 30
d-i netcfg/get_hostname string samsung-server
d-i netcfg/get_domain string local
d-i mirror/country string manual
d-i mirror/http/hostname string deb.debian.org
d-i mirror/http/directory string /debian
d-i mirror/http/proxy string
d-i anna/choose_modules string network-console
d-i network-console/password password <TEMP_INSTALLER_PASSWORD>
d-i network-console/password-again password <TEMP_INSTALLER_PASSWORD>
EOF

# 3. Pack extra.cpio.gz (keeping original initrd.gz untouched!)
(cd out/extra && find . | sed 's|^\./||' | grep -v '^\.$' | cpio -H newc -o --quiet | gzip -9 > ../extra.cpio.gz)

# 4. Write E:\boot\grub\grub.cfg with conditional stopwatch fallbacks
cat > out/grub.cfg << 'EOF'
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
EOF
```

Copy `out/extra.cpio.gz` to `E:\debian-installer\amd64\extra.cpio.gz` and `out/grub.cfg` to `E:\boot\grub\grub.cfg`, set the one-shot `bootsequence`, reboot, and within ~68 seconds (`t=46s` DHCP, `t=68s` `SSH-2.0-OpenSSH_10.0p2 Debian-7+deb13u4`), connect via:

```bash
ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null installer@<LAN_IP>
```
