# AGENTS.md — Instructions for AI Agents

This repository documents a battle-tested workflow for migrating a broken-screen UEFI Windows laptop (Samsung NP550P5C, 2012) to a headless Debian 13 (`trixie`) home server **without disassembling the screen or seeing the BIOS**.

## Hard Invariants (Do Not Violate)

1. **Always use one-shot UEFI boot (`bootsequence`):**
   - Never overwrite Windows Boot Manager (`{bootmgr}`) or change the permanent boot order before Debian is installed and verified.
   - Use `bcdedit /set {fwbootmgr} bootsequence {<NEW_GUID>}` so any failed boot automatically falls back to Windows on the next power-cycle.
2. **Preserve Debian 13 `usrmerge` symlinks in overlay CPIOs:**
   - Debian 13's `netboot` `initrd.gz` contains symlinks: `bin -> usr/bin`, `sbin -> usr/sbin`, `lib -> usr/lib`, `lib64 -> usr/lib64`.
   - **NEVER** include a top-level `lib/` directory entry in an overlay CPIO (`extra.cpio.gz`). Linux's `clean_path()` in `init/initramfs.c` will delete the `lib -> usr/lib` symlink and break `/lib/preseed/preseed.sh` and shared libraries at boot.
   - Always place firmware exclusively under `usr/lib/firmware/` and run `scripts/validate-initramfs.sh` before deploying.
3. **Place `grub.cfg` at `/boot/grub/grub.cfg`:**
   - Debian 13 `netboot`'s `grubx64.efi` loads `/debian-installer/amd64/grub/x86_64-efi/grub.cfg`, which executes `source /boot/grub/grub.cfg`.
4. **Do NOT pass `auto=true` without `url=`:**
   - When `/preseed.cfg` is embedded in the initramfs, omit `auto=true` and pass `priority=critical locale=en_US.UTF-8 keymap=us DEBIAN_FRONTEND=text ---`. Passing `auto=true` without `url=` pauses at an interactive URL prompt.
5. **Never run `apt-get autoremove` after purging GNOME without pinning `sudo`, `openssh-server`, and the active network manager as manual:**
   - Run `sudo apt-mark manual sudo openssh-server iproute2 ifupdown network-manager systemd-timesyncd` first.
6. **Protect data disks & mount dependencies:**
   - Use `nofail,x-systemd.device-timeout=15s` in `/etc/fstab` for secondary HDDs so the server still boots if the HDD fails.
   - Add `RequiresMountsFor=/srv/dados` to `qbittorrent-nox` and `jellyfin` systemd units so they never write to the OS SSD if the HDD is unmounted.

## Blind Debugging Pattern

When working on a headless machine with no video output during boot, use **distinct timed `sleep N; reboot` branches** in `grub.cfg` (e.g., 20s / 40s / 60s / 80s) paired with a stopwatch watching when the fallback OS SSH returns. This isolates UEFI/Secure Boot vs GRUB config path vs `linux` vs `initrd` vs kernel execution in a single reboot.
