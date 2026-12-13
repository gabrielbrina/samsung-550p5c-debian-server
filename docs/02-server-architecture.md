# 02 — Debian 13 Headless Server Architecture

## Base System Hardening & Headless Config

- **Target:** `multi-user.target` (no GUI / GNOME purged, ~590 MB used / 7.1 GiB available RAM out of 8 GB).
- **Lid-Close & Power (`/etc/systemd/logind.conf.d/99-server-lid.conf`):**
  ```ini
  [Login]
  HandleLidSwitch=ignore
  HandleLidSwitchExternalPower=ignore
  HandleLidSwitchDocked=ignore
  IdleAction=ignore
  ```
  Plus `systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`.
- **Monitoring & Maintenance:**
  - `lm-sensors` (`coretemp` CPU core monitoring — note: Windows ACPI thermal zones reported a misleading ~28°C while actual Linux `coretemp` sensors read ~74–76°C under load, flagging future thermal paste/dust maintenance).
  - `smartmontools` (SSD/HDD health monitoring).
  - `unattended-upgrades` (automatic Debian 13 security updates through 2030).
  - **OpenSSH 10.0p2:** Native post-quantum hybrid key exchange (`mlkem768x25519-sha256`), key-based auth only.

---

## Storage Layout

- **SSD (240 GB, `ext4`):** `/`, `/boot/efi`, swap (8 GB), service configs, and Jellyfin metadata/cache (`/var/lib/jellyfin`, `/var/cache/jellyfin`).
- **HDD (1 TB, `ext4` mounted at `/srv/dados`):**
  ```fstab
  UUID=<HDD_UUID> /srv/dados ext4 defaults,noatime,nofail,x-systemd.device-timeout=15s 0 2
  ```
  Directory tree (owned by `<USER>:media`, mode `2775` setgid so downloads are immediately readable by Jellyfin and support hardlinks on the same filesystem):
  ```text
  /srv/dados/
  ├── torrents/
  │   ├── incompletos/
  │   └── completos/
  ├── midia/
  │   ├── filmes/
  │   ├── series/
  │   ├── documentarios/
  │   └── musica/
  ├── compartilhado/
  └── backups/
  ```

---

## Services

| Service | Port | Notes |
|---|---|---|
| `tailscaled` | — | Zero-port-forwarding remote access (`samsung-server`, Key Expiry disabled in admin console) |
| `ssh` (OpenSSH 10) | `22` | Post-quantum KEX (`mlkem768x25519-sha256`), key auth |
| `qbittorrent-nox` | `8080` | Dedicated `qbittorrent:media` user, `UMask=0002`, `RequiresMountsFor=/srv/dados`, saves to `/srv/dados/torrents/` |
| `jellyfin` | `8096` | Official Debian `trixie` repo, `RequiresMountsFor=/srv/dados`, member of `media,render,video` groups |

### Hardware Acceleration (Intel HD Graphics 4000 / Ivy Bridge)
- Installed `i965-va-driver` + `vainfo` (`/dev/dri/renderD128` accessible to `jellyfin`).
- **Jellyfin Dashboard → Playback → Transcoding:** select **VA-API** (`/dev/dri/renderD128`) for H.264, and prioritize **Direct Play** (H.264 1080p, AAC audio, external `.srt` subtitles) for remote streaming over Tailscale and local playback on the LG OLED C1 (webOS 6.0 official Jellyfin app).
- **Networking:** Keep router ports closed to the public internet. Reserve the LAN IP in the router's DHCP table for the LG TV (`http://<LAN_IP>:8096`), and use Tailscale (`http://samsung-server:8096` / `http://samsung-server:8080`) remotely.
