# Samsung 550P5C (2012) → Headless Debian 13 Home Server

Transforming a 2012 **Samsung Series 5 (NP550P5C)** laptop with a **completely broken internal LCD**, **no external VGA/HDMI output during BIOS/POST**, and a **dead battery** into a quiet, reliable 24/7 **Debian 13 (`trixie`)** headless home server for:

- **qBittorrent (`qbittorrent-nox`)** — headless torrent server
- **Jellyfin** — local streaming (LG webOS OLED TV) & remote streaming over Tailscale with Intel Ivy Bridge **VA-API (`i965`)**
- **Tailscale** — zero-port-forwarding remote access & SSH
- **OpenSSH 10** — post-quantum hybrid key exchange (`mlkem768x25519-sha256`)

## Hardware Profile

| Component | Spec |
|---|---|
| Model | Samsung NP550P5C (2012), AMI UEFI Firmware (`P03ABI`, Secure Boot enabled) |
| CPU | Intel Core i7-3630QM (4C/8T @ 2.40 GHz, Intel HD Graphics 4000) |
| RAM | 8 GB DDR3 |
| OS Disk | 240 GB SATA SSD (Kingston SA400S37240G, GPT) |
| Data Disk | 1 TB SATA HDD (Seagate/Samsung ST1000LM024, GPT → `ext4` at `/srv/dados`) |
| Network | Realtek RTL8168e Gigabit Ethernet (`PCI\VEN_10EC&DEV_8168&REV_06`) |
| Display Constraint | Internal LCD broken; external VGA only initializes after OS graphics drivers load (no BIOS/WinRE/GRUB video) |

## Documentation

1. **[01 — Headless UEFI Boot & Debian 13 `network-console` Install (No BIOS Screen Required)](docs/01-headless-uefi-install.md)**
   - Booting a USB installer from Windows via one-shot `bcdedit /set {fwbootmgr} bootsequence` (safe fallback to Windows on reboot)
   - Blind GRUB debugging with a **20s / 60s `sleep + reboot` stopwatch test**
   - Uncovering the Debian 13 `netboot` traps (`x86_64-efi/grub.cfg` sourcing `/boot/grub/grub.cfg`, `auto=true` URL prompt, and `usrmerge` `lib -> usr/lib` initramfs collision)
   - Building a clean `extra.cpio.gz` with `firmware-realtek` (`usr/lib/firmware/rtl_nic`) + `preseed.cfg` for automatic SSH (`network-console`)
2. **[02 — Post-Install Server Architecture](docs/02-server-architecture.md)**
   - Storage layout (SSD for OS/Jellyfin DB/cache, 1 TB HDD `ext4` with `nofail` & hardlinks)
   - `systemd-logind` lid-close ignore, broken LCD backlight disable, `lm-sensors`, `smartmontools`, `unattended-upgrades`
   - Tailscale, `qbittorrent-nox`, and Jellyfin + VA-API (`i965-va-driver`)
3. **[03 — Troubleshooting Index (Symptom → Root Cause → Fix)](docs/03-troubleshooting-index.md)**
   - Quick lookup table indexed by exact error messages and boot symptoms
4. **[04 — Encrypted pCloud EU Backups (`rclone crypt`)](docs/04-encrypted-pcloud-backups.md)**
   - Automated off-SSD staging on `/srv/dados/backups/` and encrypted `rclone crypt` backups to pCloud EU (`eapi.pcloud.com`) with `cryptcheck` verification and restore drills
5. **[05 — Omarchy Server Watch List, MAM-Safe qBittorrent Blueprint & Cutover Prep](docs/05-omarchy-server-watch-and-prep.md)**
   - Current stay-on-Debian-13 decision, `plans/server.md` release gates, MyAnonamouse qBittorrent pinning (`5.0.1–5.2.x`, 1 active client), and blind-safe cutover checklist
6. **[06 — IPv6 Privacy for MAM (RFC 7217 `stable-privacy` MAC-Leak Fix)](docs/06-ipv6-privacy-mam.md)**
   - Eliminates EUI-64 (`ff:fe`) MAC leaks on IPv6 using RFC 7217 `stable-privacy` without rotating outbound addresses or risking headless SSH access
7. **[07 — Roadmap 2027 (`samsung-server`)](docs/07-roadmap-2027.md)** — priorização prática (cofre de senhas, BRINA Home, bot Telegram, backup cruzado e utilidades pessoais)

## For AI Agents & Reproducible Scripts

- **[`llms.txt`](llms.txt)** — structured index for LLMs and AI agents
- **[`AGENTS.md`](AGENTS.md)** — hard invariants and blind-debugging patterns for AI agents
- **[`scripts/build-headless-usb.sh`](scripts/build-headless-usb.sh)** — builds `extra.cpio.gz` + conditional `grub.cfg`
- **[`scripts/validate-initramfs.sh`](scripts/validate-initramfs.sh)** — verifies an overlay CPIO does not overwrite Debian 13 `usrmerge` symlinks (`bin`, `sbin`, `lib`, `lib64`)

## Security Note

All configs, IPs, credentials, and identifiers in this repository are sanitized placeholders. Never expose qBittorrent (`:8080`) or Jellyfin (`:8096`) directly to the public internet — use Tailscale for remote access.
