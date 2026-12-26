# 04 — Encrypted Off-Site Backups to pCloud EU (`rclone crypt`)

This guide configures automated, encrypted daily backups for `samsung-server` (Debian 13):

1. **Stage off the 240 GB OS SSD** onto `/srv/dados/backups/staging/<YYYY-MM-DD-HHMMSS>/` (1 TB HDD, mode `0700`, `root:root`, outside Samba/shared folders).
2. **Validate completeness and encryption BEFORE uploading**: fail hard if any required DB/key/config is missing or stale, or if the target `rclone` remote is not `type = crypt` backed by `pcloud` at `eapi.pcloud.com`.
3. **Encrypt client-side** with `rclone crypt` (standard filename encryption, directory name encryption, content encryption).
4. **Upload unidirectionally** (`rclone copy`, never `-L`) to immutable remote run paths on **pCloud EU (`eapi.pcloud.com`)**.
5. **Verify every daily and weekly upload** with bidirectional `rclone cryptcheck` before writing `.verified` or pruning old snapshots.

## What Is Backed Up (All Mandatory)

| Service | Source | Method |
|---|---|---|
| **BrinaBooks + BookOrbit** | Latest snapshot in `/home/brina/.local/share/brinabooks/snapshots/<YYYYMMDD-HHMMSS>/` (max age `36h`) | Read-only copy; requires non-empty `catalog.sqlite3` (`books` table), `queue.sqlite3` (validated with `PRAGMA quick_check` + non-empty schema), `.env` (exactly one 64-hex `AI_ENCRYPTION_KEY`), `login.sha256`, and `bookorbit.dump` (verified with `pg_restore --list` if installed; no bypass flag) |
| **Jellyfin** | `/var/lib/jellyfin/data/*.db` and `/etc/jellyfin/` | Hot SQLite backup API with monotonic deadline + `PRAGMA quick_check` (requires `>= 1` DB); caches, transcodes, metadata images, and media excluded |
| **qBittorrent** | `/home/qbittorrent/.config/qBittorrent/` and `/home/qbittorrent/.local/share/qBittorrent/BT_backup/` | Read-only copy, **encrypted via `rclone crypt` before upload** |

> **WARNING — MyAnonamouse (MAM) rule:** `backup-to-pcloud.sh` never stops, restarts, or spawns a second qBittorrent instance. Never run a second qBittorrent client against your MAM account concurrently during backup or restore testing.

## 1. Verify Paths & HDD UUID on `samsung-server` (One-Time)

SSH into `samsung-server` and confirm the exact paths and HDD UUID:

```bash
findmnt -n -o UUID,FSTYPE,SOURCE /srv/dados
sudo ls -la /home/brina/.local/share/brinabooks/snapshots/
sudo ls -la /var/lib/jellyfin/data/ /etc/jellyfin/
sudo ls -la /home/qbittorrent/.config/qBittorrent/ /home/qbittorrent/.local/share/qBittorrent/BT_backup/
```

Create `/etc/default/samsung-backup` (`root:root`, `chmod 600`) to pin `EXPECTED_HDD_UUID` (strongly recommended) and override any differing paths (e.g., `QBT_CONFIG_DIR`, `QBT_BT_BACKUP_DIR`):

```bash
sudo install -m 600 /dev/null /etc/default/samsung-backup
# Example contents:
# EXPECTED_HDD_UUID="<UUID_FROM_FINDMNT>"
# QBT_CONFIG_DIR="/home/qbittorrent/.config/qBittorrent"
# QBT_BT_BACKUP_DIR="/home/qbittorrent/.local/share/qBittorrent/BT_backup"
```

## 2. Install `rclone` and Configure pCloud EU + `rclone crypt`

1. Install `rclone` on `samsung-server`:
   ```bash
   sudo apt update && sudo apt install -y rclone
   rclone version
   ```
2. On a machine with a browser (e.g., your ThinkPad), authorize **pCloud EU** (`eapi.pcloud.com`):
   ```bash
   rclone authorize "pcloud"
   ```
   Complete the OAuth login in the browser (ensure the account is on the **EU** region — `eapi.pcloud.com`) and copy the returned token JSON.
3. On `samsung-server`, create `/root/.config/rclone/rclone.conf` interactively as `root`:
   ```bash
   sudo rclone config
   ```
   - Create remote `pcloud`: type `pcloud`, `hostname = eapi.pcloud.com`, paste the token JSON when prompted.
   - Create remote `pcloud-crypt`: type `crypt`, `remote = pcloud:samsung-550p5c-vault`, `filename_encryption = standard`, `directory_name_encryption = true`, `no_data_encryption = false` (script also scrubs `RCLONE_*` env vars except `RCLONE_CONFIG`).
   - Generate strong random values for both **password** and **password2 (salt)**.
4. Lock down permissions (enforced by preflight check):
   ```bash
   sudo chown root:root /root/.config/rclone/rclone.conf
   sudo chmod 700 /root/.config/rclone
   sudo chmod 600 /root/.config/rclone/rclone.conf
   ```
5. **CRITICAL — Back up your crypt password and salt immediately** in KeePassXC / Vaultwarden **plus** an offline copy. If both are lost, encrypted backups on pCloud cannot be recovered.

See [rclone.conf.example](../systemd/rclone.conf.example) for the expected layout (never commit the real config or tokens to Git).

## 3. Install Script, Pre-Create Backup Dir, and Test Before Enabling Timer

From the repo directory on `samsung-server`:

```bash
sudo install -d -m 700 -o root -g root /srv/dados/backups
sudo install -m 755 scripts/backup-to-pcloud.sh /usr/local/sbin/backup-to-pcloud.sh
sudo install -m 644 systemd/samsung-backup.service systemd/samsung-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

Run a **dry-run** and a **manual live run** first, and verify `Backup complete and verified: <RUN_ID>`:

```bash
sudo /usr/local/sbin/backup-to-pcloud.sh --dry-run
sudo systemctl start samsung-backup.service
sudo journalctl -u samsung-backup.service -n 80 --no-pager
```

`--dry-run` stages into a disposable temp directory (cleaned on exit) and never publishes or prunes snapshots.

## 4. Enable the Daily Timer (Only After Live Run Passes)

```bash
sudo systemctl enable --now samsung-backup.timer
systemctl list-timers samsung-backup.timer brinabooks-backup.timer
```

*(Note: runs daily at `05:00` + up to `10m` jitter, after `brinabooks-backup.timer` at `04:35`. `After=brinabooks-backup.service` only orders runs scheduled together; the script independently rejects stale BrinaBooks snapshots older than `36h`.)*

## 5. Retention Policy & Failure Monitoring

- **Local HDD staging** (`/srv/dados/backups/staging/`): keeps last **7** immutable `YYYY-MM-DD-HHMMSS` directories.
- **pCloud EU encrypted** (`pcloud-crypt:samsung-server/`):
  - `daily/`: keeps last **14** immutable `YYYY-MM-DD-HHMMSS` directories.
  - `weekly/`: catch-up safe ISO week (`YYYY-WXX`), created if missing for the current week, **cryptcheck-verified**, keeps last **8** weekly snapshots.
- Pruning is strictly validated (positive base-10 integers, protects the current run, max `5` deletions per run) and only executes **after** all `rclone cryptcheck` calls exit `0`.
- **Monitoring:** Check `systemctl status samsung-backup.service` and age of newest `.verified` file in `/srv/dados/backups/staging/` periodically (or hook an `OnFailure=` unit to send local/email/webhook alerts).

## 6. Monthly Restore Drill

Always restore into an empty private temporary directory as `root` (never directly over live services, and never launch a second qBittorrent client):

```bash
sudo bash -Eeuo pipefail -c '
RESTORE_DIR="$(mktemp -d)"
trap "rm -rf -- \"$RESTORE_DIR\"" EXIT
chmod 700 "$RESTORE_DIR"

export RCLONE_CONFIG=/root/.config/rclone/rclone.conf
REMOTE_RUN="<YYYY-MM-DD-HHMMSS>"

rclone copy "pcloud-crypt:samsung-server/daily/${REMOTE_RUN}" "$RESTORE_DIR"
(cd "$RESTORE_DIR" && sha256sum -c SHA256SUMS)

python3 - "$RESTORE_DIR" <<'\''PY'\''
import pathlib, sqlite3, sys

root = pathlib.Path(sys.argv[1])
jf_dbs = sorted((root / "jellyfin" / "db").glob("*.db"))
if not jf_dbs:
    raise SystemExit("No Jellyfin *.db files found in restore!")
bb_dbs = [root / "brinabooks" / "catalog.sqlite3", root / "brinabooks" / "queue.sqlite3"]
for db in [*jf_dbs, *bb_dbs]:
    if not db.is_file() or db.stat().st_size == 0:
        raise SystemExit(f"Missing or empty SQLite DB: {db}")
    con = sqlite3.connect(db)
    try:
        res = con.execute("PRAGMA quick_check").fetchone()[0]
        if res != "ok":
            raise SystemExit(f"quick_check failed for {db}: {res}")
    finally:
        con.close()
print(f"Verified {len(jf_dbs) + len(bb_dbs)} SQLite DB(s).")
PY

# Verify BookOrbit dump metadata AND 64-hex AI_ENCRYPTION_KEY (without printing value)
test -s "$RESTORE_DIR/brinabooks/bookorbit.dump"
pg_restore --list "$RESTORE_DIR/brinabooks/bookorbit.dump" >/dev/null
grep -Eq "^AI_ENCRYPTION_KEY=[\"']?[0-9a-fA-F]{64}[\"']?$" "$RESTORE_DIR/brinabooks/.env"

echo "Restore drill PASSED for ${REMOTE_RUN}."
'
```

For a full quarterly **BookOrbit** test, restore `bookorbit.dump` into an isolated temporary PostgreSQL 18 container (`pg_restore --no-owner -d bookorbit < bookorbit.dump`) and confirm tables/row counts match expectations before destroying the temp container.

## 7. Rollback

```bash
sudo systemctl disable --now samsung-backup.timer
sudo rm -f /etc/systemd/system/samsung-backup.service /etc/systemd/system/samsung-backup.timer
sudo systemctl daemon-reload
```

Existing snapshots in `/srv/dados/backups/staging/` and on `pcloud-crypt:` remain untouched.
