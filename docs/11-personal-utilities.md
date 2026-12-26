# 11 — Personal Utilities: ChangeDetection.io, Homebox & BRINA Sunday Edition

Lightweight personal utilities running on the Samsung NP550P5C (Debian 13) within a **640 MiB** permanent memory ceiling (~9% of free RAM), plus a **0 MB idle** weekly digest generator.

| Component | Port (loopback) | Tailscale Serve | Memory Ceiling | State Path (SSD) |
| --- | --- | --- | --- | --- |
| **ChangeDetection.io** (`0.71.5`, no Chromium) | `127.0.0.1:5000` | `:8450` | `384 MiB` | `/srv/local/changedetection/datastore` |
| **Homebox** (`0.27.1-rootless`, `65532:65532`) | `127.0.0.1:7745` | `:8451` | `256 MiB` | `/srv/local/homebox/data` |
| **BRINA Sunday Edition** (`systemd` timer) | none (`PrivateNetwork=yes`) | none | `384 MiB` peak / `0 MiB` idle | `/srv/dados/compartilhado/kindle/sunday-edition` |

## Stack Files

- `stacks/personal-utilities/docker-compose.yml` — Hardened compose (`restart: "no"`, `init: true`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `create_host_path: false`).
- `stacks/personal-utilities/.env.example` — Template for `/etc/default/personal-utilities` (`0600`, never commit secrets).
- `stacks/personal-utilities/watches.json` — Seed watches (Omarchy `quattro/plans/server.md`, `releases.atom`, Debian `trixie/qbittorrent-nox`, Debian tracker). **Manual MAM review only; never auto-upgrade qBittorrent.**
- `stacks/personal-utilities/scripts/sunday_edition.py` — EPUB 3 (stdlib `zipfile`/XHTML) + PDF (ReportLab + DejaVu Sans, with stdlib PDF 1.4 fallback when ReportLab is absent).
- `stacks/personal-utilities/scripts/backup_utilities.py` — Bounded hot SQLite backup for `homebox.db` (`<= 32 MiB`) + validated JSON allowlist for ChangeDetection (`<= 4 MiB`).
- `stacks/personal-utilities/systemd/personal-utilities@.service` — Foreground compose unit for `changedetection` and `homebox`.
- `stacks/personal-utilities/systemd/brina-sunday-edition.{service,timer}` — Weekly `Sun *-*-* 07:15:00 America/Sao_Paulo` offline generator with HDD mount guards (`RequiresMountsFor=/srv/dados`, `AssertPathIsMountPoint=/srv/dados`, `BindsTo=srv-dados.mount`).
- `stacks/personal-utilities/integration/samsung-backup.patch` — Opt-in patch for `scripts/backup-to-pcloud.sh` (`PERSONAL_UTILITIES_BACKUP=1`, default `0`).

## Day-1 Deployment

1. **Prerequisites:** Verify `/srv/dados` HDD UUID, `/srv/local` SSD free space, `docker >= 28`, and free loopback ports `5000` / `7745`.
2. **Pin Homebox digest** (`linux/amd64`) before first pull:
   ```bash
   docker buildx imagetools inspect ghcr.io/sysadminsmedia/homebox:0.27.1-rootless
   ```
   Set `HOMEBOX_IMAGE=ghcr.io/sysadminsmedia/homebox:0.27.1-rootless@sha256:<VERIFIED_DIGEST>` in `/etc/default/personal-utilities`.
3. **Install host packages** for BRINA Sunday Edition:
   ```bash
   sudo apt-get update && sudo apt-get install -y python3-reportlab fonts-dejavu-core acl
   ```
4. **Create unprivileged users & directories:**
   - `changedetection` (matches `CHANGEDETECTION_UID:CHANGEDETECTION_GID`) owning `/srv/local/changedetection/datastore` (`0700`).
   - `65532:65532` owning `/srv/local/homebox/data` (`0700`).
   - `brina-sunday` with read-only ACL on `/home/brina/.local/share/brinabooks/index` and write access to `/srv/dados/compartilhado/kindle/sunday-edition` (no `docker` group).
5. **Install compose, scripts, units, and env files (`0600`):**
   - Copy `stacks/personal-utilities/` to `/opt/personal-utilities/`.
   - Generate `HBOX_AUTH_API_KEY_PEPPER` locally with `openssl rand -base64 48` inside `/etc/default/personal-utilities`.
   - Set `EXPECTED_HDD_UUID` inside `/etc/default/brina-sunday-edition`.
   - Install `systemd/*.{service,timer}` into `/etc/systemd/system/` and run `sudo systemctl daemon-reload`.
6. **Start containers & initialize over SSH tunnel:**
   ```bash
   sudo systemctl enable --now personal-utilities@changedetection.service personal-utilities@homebox.service
   ssh -L 15000:127.0.0.1:5000 -L 17745:127.0.0.1:7745 <server>
   ```
   - ChangeDetection: set admin password and manually import `watches.json`.
   - Homebox: create admin account (temporarily set `HBOX_OPTIONS_ALLOW_REGISTRATION=true`, restart, create user, then set back to `false` and restart).
7. **Enable Tailscale Serve (zero Funnel):**
   ```bash
   sudo tailscale serve --bg --https=8450 http://127.0.0.1:5000
   sudo tailscale serve --bg --https=8451 http://127.0.0.1:7745
   ```
8. **Enable BRINA Sunday Edition timer:**
   ```bash
   sudo systemctl start brina-sunday-edition.service
   sudo systemctl enable --now brina-sunday-edition.timer
   ```
9. **Optional 05:00 pCloud backup hook:**
   - Apply `stacks/personal-utilities/integration/samsung-backup.patch` to `scripts/backup-to-pcloud.sh`.
   - Set `PERSONAL_UTILITIES_BACKUP=1` in `/etc/default/samsung-backup`.
   - Run `--dry-run`, verify `samsung-backup.service`, and perform an isolated restore drill.

## Backup Scope & Exclusions

- **Included (bounded positive allowlist):**
  - `homebox/homebox.db` via hot SQLite backup (`<= 32 MiB`).
  - `changedetection/changedetection.json` + `<uuid>/{watch,tag}.json` (`<= 4 MiB` total).
- **Explicitly excluded:**
  - `homebox/data/blobs/**`, WAL/SHM files.
  - ChangeDetection `history*`, `.br`, `.png`, `.gz`.
  - `/srv/local/brina-sunday/**`, `/srv/dados/compartilhado/kindle/sunday-edition/**`, `/opt/personal-utilities/**`.

## Rollback

```bash
# Disable optional backup hook first (set PERSONAL_UTILITIES_BACKUP=0 in /etc/default/samsung-backup)
sudo tailscale serve --bg --https=8450 off
sudo tailscale serve --bg --https=8451 off
sudo systemctl disable --now brina-sunday-edition.timer personal-utilities@changedetection.service personal-utilities@homebox.service
```

Retain all SSD state, pepper, blobs, editions, and backups. Never run `tailscale serve reset`, `docker compose down -v`, or `docker system prune`.
