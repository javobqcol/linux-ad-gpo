# Disaster Recovery & DC Backups (`linux-ad-gpo`)

> Short, copy-paste-ready runbook for backing up, encrypting, uploading, and restoring a `linux-ad-gpo` Domain Controller.

## 1. What `linux-ad-gpo-backup` captures (~2–20 MB)

- **Samba 4 AD DC** databases, SYSVOL, and GPOs (`samba-tool domain backup offline` — live TDB-safe snapshot, no downtime or password required).
- **`/etc/linux-ad-gpo/`** (`server.conf`, `tokens.d/`, `extensions.d/`, `pki/`, `backup-include.d/`).
- **`/var/lib/linux-ad-gpo/inventory/`** (lightweight host JSON inventory).
- **Registered extension paths** listed in `/etc/linux-ad-gpo/backup-include.d/*.list` (one absolute path per line; `#` comments ignored).

> **User files excluded by default:** `/var/lib/linux-ad-gpo/backups` and SMB `[Users]` shares are **not** included unless you pass `--include-user-backups`, keeping daily snapshots tiny and cloud-friendly.

## 2. Quick Commands

```bash
# Dry run (show included paths without writing)
sudo linux-ad-gpo-backup --dry-run

# Create a snapshot now
sudo linux-ad-gpo-backup

# List snapshots
sudo linux-ad-gpo-backup --list

# Inspect a snapshot without modifying anything
sudo linux-ad-gpo-restore /var/backups/linux-ad-gpo/dc-backup-*.tar.gz --inspect

# Enable / disable automatic daily backup (default 03:00 local, keeps 14)
sudo linux-ad-gpo-backup --install-timer
sudo linux-ad-gpo-backup --uninstall-timer
```

## 3. `/etc/linux-ad-gpo/server.conf` Keys

### DC disaster-recovery snapshots (`linux-ad-gpo-backup`)

| Key | Default | Purpose |
|---|---|---|
| `BACKUP_DC_DIR` | `/var/backups/linux-ad-gpo` | Local directory storing snapshots (`0700 root:root`) |
| `BACKUP_DC_KEEP` | `14` | Number of latest snapshots retained |
| `BACKUP_DC_KEY_FILE` | *(empty)* | Passphrase file for AES-256-CBC (PBKDF2) encryption (`.tar.gz.enc`) |
| `BACKUP_DC_RCLONE_REMOTE` | *(empty)* | Optional `rclone` remote (e.g. `gdrive:linux-ad-gpo-backups`) |
| `BACKUP_DC_SCHEDULE` | `*-*-* 03:00:00` | Systemd `OnCalendar` schedule used by `--install-timer` |

### HTTPS user folder backup quotas (`linux-ad-gpo-api`)

Restart `linux-ad-gpo-api` after changing these keys:

| Key | Default | Purpose |
|---|---|---|
| `BACKUP_DIR` | `/var/lib/linux-ad-gpo/backups` | Storage path for per-user `.tar.gz` backups |
| `BACKUP_MAX_MB` | `100` | Max size per single folder archive (`HTTP 413`) |
| `BACKUP_MAX_USER_MB` | `200` | Max total per user directory including `.prev` (`HTTP 507`; `0` = unlimited) |
| `BACKUP_MIN_FREE_MB` | `2048` | Minimum free disk space required to accept uploads (`HTTP 507`; `0` = disabled) |

## 4. Encrypted Cloud Backup (Google Drive via `rclone`)

> **Never upload an unencrypted AD DC backup to the cloud.** `linux-ad-gpo-backup` refuses to upload via `rclone` unless `BACKUP_DC_KEY_FILE` is set.

```bash
# 1. Create a strong encryption key file (store a copy offline!)
sudo install -d -m 0700 /root/.config
sudo sh -c 'openssl rand -base64 32 > /root/.config/linux-ad-gpo-backup.key'
sudo chmod 0600 /root/.config/linux-ad-gpo-backup.key

# 2. Configure rclone once (follow browser prompt or copy rclone.conf)
sudo apt-get install -y rclone
sudo rclone config

# 3. Add to /etc/linux-ad-gpo/server.conf:
BACKUP_DC_KEY_FILE="/root/.config/linux-ad-gpo-backup.key"
BACKUP_DC_RCLONE_REMOTE="gdrive:linux-ad-gpo-backups"

# 4. Run once to verify, then enable daily timer
sudo linux-ad-gpo-backup
sudo linux-ad-gpo-backup --install-timer
```

## 5. Restoring a Snapshot

```bash
# Inspect first
sudo linux-ad-gpo-restore /path/to/dc-backup-HOST-STAMP.tar.gz.enc \
  --key-file /root/.config/linux-ad-gpo-backup.key --inspect

# Restore /etc/linux-ad-gpo, inventory, and extension paths
sudo linux-ad-gpo-restore /path/to/dc-backup-HOST-STAMP.tar.gz.enc \
  --key-file /root/.config/linux-ad-gpo-backup.key
```

To restore the **Samba 4 AD** database itself on a clean replacement host, extract the inner `samba-backup-*.tar.bz2` and run the official command printed by `linux-ad-gpo-restore`:

```bash
samba-tool domain backup restore \
  --backup-file=<samba-backup.tar.bz2> \
  --targetdir=/var/lib/samba \
  --newservername=<NEW_DC_NAME> \
  --site=Default-First-Site-Name
```

## 6. Two-Server Redundancy (DC1 + DC2)

From `dc01`, provision a clean Debian 13 host (with a **static IP**) as a secondary Samba 4 AD DC:

```bash
sudo linux-ad-gpo-add-replica --host 10.10.0.11 --hostname dc02 --ssh-user admin
```

After it finishes, complete the 2 manual steps printed by the script:
1. Add `dc02`'s static IP as **secondary DNS** in your DHCP server / router (`DNS1=<dc01>, DNS2=<dc02>`).
2. Authorize `dc02`'s printed `PUBKEY_FOR_DC1` in `/root/.ssh/authorized_keys` on `dc01`, then enable `linux-ad-gpo-sysvol-sync.timer` on `dc02` (syncs `SYSVOL` every 10 minutes — Samba 4 on Linux does not replicate `SYSVOL` natively).

If `dc01` fails permanently, run `sudo samba-tool fsmo seize --force` on `dc02` and restore configs from the latest snapshot.

## 7. Dedicated File Server (Optional, Recommended by Samba)

To keep heavy file I/O off the AD DC, provision a clean Debian 13 host (with a **static IP**) as a Samba Domain Member:

```bash
sudo linux-ad-gpo-add-fileserver --host 10.10.0.12 --hostname files01 --dc2 10.10.0.11 --ssh-user admin
```

Creates `//files01.<domain>/Users` (`1730` sticky per-user) and `//files01.<domain>/Shared`. Then point your GPO Shares / Folder Redirection in Cockpit (`plasma-gpo`) to `files01`.
