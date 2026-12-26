# 05 — Omarchy Server Watch List, MAM-Safe qBittorrent Blueprint & Cutover Prep

## Current Decision

| Host | Current OS | Decision | Rationale |
|---|---|---|---|
| **Samsung 550P5C** (headless home server) | **Debian 13 (`trixie`)** | **Stay on Debian 13** | Broken internal LCD with zero BIOS/POST/GRUB video output, Secure Boot enabled on 2012 AMI UEFI (`P03ABI`), ~590 MB RAM baseline, OpenSSH 10 (PQ KEX), Debian currently packages `qbittorrent-nox` `5.1.0-2` (still verify version after updates). Migrating today is a *want* (ecosystem consistency), not a *need*. |
| **Surface Pro 4** (secondary 24/7 server + desktop) | **Omarchy `4.5.0-3`** (Arch, `linux-surface`) | **Keep as-is** | Already runs Omarchy with Secure Boot disabled and Btrfs (`chattr +C` No-CoW on torrents). No official in-place desktop-to-server conversion exists, and it still serves dual desktop + server duty. |

**Data layer decision:** Keep `/srv/dados` (1 TB `ext4` HDD) completely decoupled from the OS disk as-is, and protect SSD-local service state with encrypted off-site backups (see [04 — Encrypted pCloud EU Backups](04-encrypted-pcloud-backups.md)).

---

## Omarchy Server Watch List

> **Status note (Dec 2026):** **Omarchy Server** is currently an official design doc ([`plans/server.md`](https://github.com/omacom/omarchy/blob/quattro/plans/server.md) on the `quattro` branch), **not** a confirmed release shipping in Omarchy `4.7.0`. Unattended `cidata` (cloud-init NoCloud) installation already exists separately in Omarchy docs; the Server edition itself is still proposed.

### What `plans/server.md` Proposes

Omarchy Server is planned as a **second edition built from the same repository** (not a fork or runtime toggle on desktop) to avoid maintenance drift:

- **Subtractive package list:** Removes Hyprland, Quickshell, and graphical/GUI desktop packages from `omarchy-base.packages`.
- **Headless base:** Arch Linux base, console `getty` login, and **key-only SSH** enabled from first boot.
- **BBS-style front door / TUI:** Themed `/etc/issue`, ANSI wordmark login splash, and interactive hotkey menu `omarchy-server-menu` (bash + `gum`) bridged to central `themes/*/colors.toml` palettes.
- **Built-in server toolbox:** Core `omarchy` CLI, `btop`, `lazygit`, `lazydocker`, `lazyjournal`, **Docker + Docker Compose**, **UFW** (default-deny incoming), **Btrfs + Snapper** snapshots (with systemd lingering for scheduled jobs), and the shared `omarchy update` / `omarchy-migrate` pipeline.
- **Unattended provisioning & networking:** Reuses Omarchy's existing `cidata` (cloud-init NoCloud) drive support (`user_configuration.json`, `user_credentials.json`, `authorized_keys`, optional `tailscale_authkey`), plus native Tailscale support.
- **Ecosystem companions:** `plans/dots.md` for multi-machine dotfile sync between workstation and servers, and My Own Data Center (MODC) for companion self-hosting management.

### What to Observe as the Community Adopts It

Before planning a migration, watch real-world community feedback on:

1. **Unattended `cidata` reliability on bare-metal UEFI hardware** (especially older AMI firmwares without serial/video fallback).
2. **Headless LUKS remote unlock (`encryptssh`)** stability across kernel/initramfs upgrades and storage TRIM support through `dm-crypt` (unconfirmed milestone item; verify in official release notes before relying on it).
3. **`omarchy update` and `omarchy-migrate` ergonomics** on always-on headless nodes (unattended breaking changes, reboot cadence, recovery without a screen).
4. **Btrfs + Snapper rollback** behavior when there is no visual bootloader menu (Limine/UKI fallback without display).
5. **Rolling-release dependency friction** for pinned services (specifically `qbittorrent-nox` / `libtorrent`) and mature `plans/dots.md` sync.

### Three Mandatory Release Gates (Samsung 550P5C)

Current Omarchy installation docs require disabling Secure Boot and note that encrypted installs can still require an interactive first-boot passphrase. Do **not** begin migrating the Samsung 550P5C until **all three** gates are verified true:

1. **Official Server ISO / edition is released** — shipped and documented in `omacom/omarchy` (moving past `plans/server.md` RFC/design status).
2. **Headless boot without an invisible LUKS prompt** — official `cidata` support for **unencrypted root** *or* verified, reliable **`encryptssh`** remote unlock over early wired Ethernet (ordinary first-boot Tailscale enrollment cannot unlock encrypted root).
3. **Boot firmware & NIC readiness** — verified **Secure Boot** strategy on the 2012 AMI UEFI (`P03ABI`) covering both installer and installed boot chains (signed UKI/shim accepted while Secure Boot remains enabled, or a verified safe procedure to disable Secure Boot without video) **and** confirmation that `r8169` plus matching **`rtl_nic/rtl8168e-*.fw`** firmware (Realtek `RTL8168e`) are present in both installer and target initramfs.

---

## MyAnonamouse (MAM) Strict Requirements & qBittorrent Decoupling Blueprint

Private tracker rules create a hard constraint on rolling-release OS migrations:

- **Allowed client versions:** **qBittorrent `5.0.1–5.2.x` only.** Versions **`5.3.x` are banned.**
- **Concurrency limit:** **1 active client per account.** Never run the old Debian instance and a new server instance concurrently.

Debian 13 (`trixie`) currently packages `qbittorrent-nox` **`5.1.0-2`**. While Debian stable changes slowly, the release lifecycle does not guarantee that exact package version or individual application security coverage through 2030 — always verify the installed version after upgrades. On a rolling distro like Arch/Omarchy, upgrades will eventually push past `5.2.x`, so decouple qBittorrent from host OS upgrades before migrating.

### Option A (Recommended): Docker Pinned to `5.1.x` / `5.2.x`

Running `qbittorrent-nox` in Docker isolates both qBittorrent and its `libtorrent` version from rolling host updates:

- **Pin an explicit image tag and immutable digest** in the `5.1.x` or `5.2.x` series (never `:latest` or a floating major tag). Verify the exact executable version string and MAM whitelist status before every bump and before tracker connectivity.
- **Systemd-only lifecycle & mount safety (no Docker autostart bypass):**
  - Set **`restart: "no"`** on the container. Do **not** use `restart: unless-stopped`, which lets Docker restart the container independently of systemd mount guards.
  - Manage the compose stack via a dedicated systemd unit with **`RequiresMountsFor=/srv/dados`** and **`AssertPathIsMountPoint=/srv/dados`**.
  - Use explicit **long `type: bind` mount syntax** with **`create_host_path: false`** so Docker never creates missing `/srv/dados/torrents` directories on the 240 GB OS SSD if the HDD is unmounted.
- **Port & firewall exposure (Docker bypasses UFW):**
  - Published Docker ports bypass standard UFW input rules. Enforce Docker-compatible filtering (e.g., `DOCKER-USER` chain, including IPv6) and bind the WebUI strictly to a trusted address (`<LAN_IP>` or `<TS_IP>` — never `0.0.0.0:8080`).
  - BitTorrent peer port: **`51413/tcp` and `51413/udp`** (the only port forwarded on the router). Set the image's internal listening port variable if required (e.g., `TORRENTING_PORT=51413` on LinuxServer.io images).
- **Permissions & backup paths:**
  - Set `PUID` / `PGID` to match the host `qbittorrent` user and `:media` group GID (`<MEDIA_GID>`).
  - Set `UMASK=002` (equivalent to systemd `UMask=0002`) so completed downloads remain group-writable for Jellyfin and BrinaBooks hardlinks.
  - Keep container paths identical to host paths (`/srv/dados/torrents:/srv/dados/torrents`) so `.fastresume` files work unmodified.
  - Update backup source paths in `/etc/default/samsung-backup` to point at the Docker config directory (`/srv/local/qbittorrent/config`).

Example Compose service snippet (placeholders only):

```yaml
services:
  qbittorrent:
    image: <PINNED_QBT_IMAGE>:<5.1.x_OR_5.2.x_TAG>@sha256:<IMAGE_DIGEST>
    container_name: qbittorrent
    restart: "no" # Managed exclusively by systemd with RequiresMountsFor=/srv/dados
    environment:
      - PUID=<QBT_UID>
      - PGID=<MEDIA_GID>
      - UMASK=002
      - TZ=<TIMEZONE>
      - WEBUI_PORT=8080
      - TORRENTING_PORT=51413
    volumes:
      - type: bind
        source: /srv/local/qbittorrent/config
        target: /config
        bind:
          create_host_path: false
      - type: bind
        source: /srv/dados/torrents
        target: /srv/dados/torrents
        bind:
          create_host_path: false
    ports:
      - "51413:51413"
      - "51413:51413/udp"
      - "<LAN_IP>:8080:8080"
```

### Option B (Native Package on Arch/Omarchy): `pacman.conf` `IgnorePkg`

If running native `qbittorrent-nox` instead of Docker:

1. Ensure an approved **`5.0.1–5.2.x`** package is already installed first — `IgnorePkg` only suppresses upgrades during `pacman -Syu`, it does **not** select or enforce an approved initial version.
2. Pin the package in `/etc/pacman.conf`:
   ```ini
   IgnorePkg = qbittorrent-nox
   ```
3. Preserve the same systemd guardrails as Debian 13:
   - `User=qbittorrent`, `Group=media`, `UMask=0002`
   - `RequiresMountsFor=/srv/dados` and `AssertPathIsMountPoint=/srv/dados`
4. **Trade-off:** Holding a single package on Arch can eventually hit shared-library (`qt6`, `libtorrent-rasterbar`, `boost`) ABI mismatches during full system upgrades (`pacman -Syu`). For long-lived MAM pinning on a rolling host, **Option A (Docker)** is strongly preferred.

### Preserving `BT_backup` & Config (Zero Mass Re-Download)

1. **Stop and inhibit the old client first** (`sudo systemctl disable --now qbittorrent-nox` and verify no active process remains) so `.fastresume` files are flushed cleanly and the **1 active client per account** rule is strictly honored.
2. **Copy `qBittorrent.conf` + `BT_backup/`** (containing `.torrent` and `.fastresume` state) to encrypted staging / `pcloud-crypt:` only — **never** to open cloud storage, Git, or Samba shares.
3. **Restore into the new pinned instance while offline/paused**, keeping save paths identical (`/srv/dados/torrents/incompletos` and `/srv/dados/torrents/completos`).
4. **Verify before announcing to trackers:**
   - Check the executable version string is inside **`5.0.1–5.2.x`**.
   - Check torrents show as **Seeding / Complete** (not triggering a blind mass re-download or missing-files error).
   - Confirm `51413/tcp+udp` is reachable externally, `8080` is LAN/Tailscale-only (verified against Docker firewall rules), and the fixed network identity matches expectations.
   - Confirm no old client (Debian SSD, Surface Pro 4, or prior container) can auto-start simultaneously.

---

## Safe Cutover Checklist (When Gates Are Met)

### 1. Pre-Cutover Freeze, Stop & Manual Off-SSD Snapshot
- [ ] Record current host metadata: static LAN IP (`<LAN_IP>/24`, gateway `<GATEWAY_IP>`), `media` group GID (`<MEDIA_GID>`), service UIDs/GIDs, target SSD model/serial/capacity, and Tailscale node settings.
- [ ] **Stop and disable `qbittorrent-nox` first** (`sudo systemctl disable --now qbittorrent-nox`) and verify no client process is running — ensures clean `.fastresume` state and enforces MAM's 1-client rule.
- [ ] Take a **manual one-off snapshot** into `/srv/dados/backups/pre-omarchy/` *(this special directory is not created automatically by `scripts/backup-to-pcloud.sh`)* and verify an encrypted copy in `pcloud-crypt:` (`rclone cryptcheck` passes):
  - BrinaBooks snapshot (`.env` including non-empty `AI_ENCRYPTION_KEY`, `bookorbit.dump` via `pg_dump`, SQLite DBs, `login.sha256`, `settings.json`).
  - Jellyfin DB/config (`/var/lib/jellyfin/data/`, `/etc/jellyfin/` — excluding caches/transcodes).
  - Stopped qBittorrent `qBittorrent.conf` + `BT_backup/`.

### 2. Blind-Safe Boot Strategy (No BIOS/GRUB Video)
- [ ] **Lowest-risk option (recommended):** Swap in a **spare 2.5" SATA SSD** for the Omarchy Server install so the working Debian 13 Kingston `SA400S37240G` SSD stays completely untouched as an instant physical rollback.
- [ ] **One-shot UEFI `BootNext` (`--create-only`):** Never modify `BootOrder` permanently before the new OS is verified. Record `efibootmgr -v` before and after, use **`--create-only` (`-C`)** (not `--create`) so `BootOrder` stays untouched, verify the exact EFI partition and loader path, and then set `BootNext`:
  ```bash
  efibootmgr -v
  sudo efibootmgr --create-only --disk <USB_DISK> --part 1 --label "Omarchy-Server-USB" --loader '\EFI\BOOT\BOOTX64.EFI'
  sudo efibootmgr --bootnext <NEW_ENTRY_NUM>
  efibootmgr -v # Confirm BootOrder is IDENTICAL to before
  ```
- [ ] Rehearse the timed `sleep N; reboot` stopwatch fallback pattern from [`AGENTS.md`](../AGENTS.md) **with destructive unattended provisioning detached** to validate bootloader / Secure Boot behavior blindly before any disk writes.

### 3. Protect `/srv/dados` During Install
- [ ] Identify the target 240 GB SSD by **model, serial, and capacity** in `cidata` `user_configuration.json` — disconnect the 1 TB Seagate HDD (`ST1000LM024`) physically during installation where practical.
- [ ] After first SSH login, recreate the `:media` group with the exact prior GID (`<MEDIA_GID>`) and re-add `/srv/dados` by UUID in `/etc/fstab`:
  ```fstab
  UUID=<HDD_UUID> /srv/dados ext4 defaults,noatime,nofail,x-systemd.device-timeout=15s 0 2
  ```
- [ ] Confirm `2775` setgid permissions and hardlink **inode identity** between `/srv/dados/torrents/completos` and `/srv/dados/midia/brinabooks`.

### 4. Post-Install Hardware & Service Restoration
- [ ] **Intel HD 4000 (Ivy Bridge) VA-API:** On Arch/Omarchy install legacy **`libva-intel-driver` (`i965`)** + **`libva-utils`** (provides `vainfo`); do **not** install `intel-media-driver` (`iHD`). HD 4000 supports H.264, MPEG-2, VC-1, and JPEG decode (no HEVC/4K). Verify acceleration as the actual `jellyfin` service user.
- [ ] **Hardware monitoring:** Install **`lm_sensors`** and **`smartmontools`**.
- [ ] **Headless power policy:** Configure `logind` lid-close ignore (`/etc/systemd/logind.conf.d/99-server-lid.conf`), explicitly test lid-close behavior, and mask `sleep.target`, `suspend.target`, `hibernate.target`, `hybrid-sleep.target`.
- [ ] **Networking & firewall:** Configure static wired IP `<LAN_IP>/24`, join Tailscale (disable key expiry), enable UFW (default-deny incoming; WAN-forward only `51413/tcp+udp`; keep `22`, `8080`, `8096`, `8787`, `8788` LAN/Tailscale-only, including Docker `DOCKER-USER`/IPv6 rules).
- [ ] **Jellyfin:** Restore config/DB, add `jellyfin` to `media,render,video`, verify `/dev/dri/renderD128` VA-API H.264 as `jellyfin`, add `RequiresMountsFor=/srv/dados`.
- [ ] **BrinaBooks + BookOrbit:** Redeploy compose stack, confirm read-only `/books`, private `/data`, `BOOKORBIT_FIX_PERMISSIONS=true`, and library organization modes; restore `.env` (`AI_ENCRYPTION_KEY`) + `pg_dump` + SQLite state; enable `brinabooks.service`, `brinabooks-backup.timer`, and `samsung-backup.timer` (see [04 — Encrypted pCloud EU Backups](04-encrypted-pcloud-backups.md)).
- [ ] **qBittorrent (MAM-safe):** Start the pinned `5.1.x`/`5.2.x` instance via systemd (with `RequiresMountsFor=/srv/dados` and `AssertPathIsMountPoint=/srv/dados`) using the restored `qBittorrent.conf` + `BT_backup`; verify version string, seeding state, and port `51413/tcp+udp`.

### 5. Rollback Plan
- **Before SSD wipe (`--create-only` + `BootNext`):** Power-cycle the machine — one-shot `BootNext` clears automatically and unchanged `BootOrder` boots back into Debian 13.
- **With spare SSD swap:** Requires **physical restoration** — power off, reinstall the original Kingston `SA400S37240G` SSD, and ensure the Omarchy drive is offline first to respect MAM's 1-client rule.
- **After in-place wipe:** Keep a verified Debian 13 `netboot` + `extra.cpio.gz` USB ([01 — Headless UEFI Boot & Install](01-headless-uefi-install.md)), validated with **`scripts/validate-initramfs.sh`** to preserve `usrmerge` symlinks, plus `/srv/dados/backups/pre-omarchy/` ready for rapid restoration.
