# Network Shares, Folder Redirection & Compressed HTTPS Backup

> Complete English operational guide for configuring decoupled Samba shares on the AD DC, selective XDG Folder Redirection, and zero-shell compressed HTTPS folder backups.

---

## 1. Managing Samba Shares (`linux-ad-gpo-share`)

`linux-ad-gpo` keeps `/etc/samba/smb.conf` strictly pure for Samba 4 AD DC (`[global]`, `[netlogon]`, `[sysvol]`, and `include = /etc/samba/shares.conf`). Optional shares are managed cleanly in `/etc/samba/shares.d/*.conf` under `/srv/samba/shares/<name>`.

> **Security rule (R-41):** Never create a personal/user-folders share (`[Users]`) with `--mode rw`. Always use **`--mode per-user`** (alias: `home`).

### Share modes

| Mode | Use case | Root directory | Subfolders / files |
|---|---|---|---|
| `ro` | Read-only shared resources (templates, manuals, assets) | `0755`, group `r-x` | Inherited `r-x` for `--group` |
| `rw` | Collaborative team folder (everyone edits everyone's files) | `2775`, group `rwx` | Inherited `rwx` for `--group` |
| `per-user` (`home`) | Isolated per-user folders (Folder Redirection / personal drives) | Sticky `1730`, group `-wx` (traverse/create only, **cannot list**) | `0700`/`0600` owner + `Domain Admins` only; `hide unreadable = yes` |

### Common commands

```bash
# List managed shares
sudo linux-ad-gpo-share list

# Create isolated per-user share for Folder Redirection (REQUIRED mode for Users!)
sudo linux-ad-gpo-share add Users --mode per-user --group "Domain Users" --comment "Per-user folders"

# Create a read-only shared folder
sudo linux-ad-gpo-share add Shared --mode ro --group "Domain Users" --comment "Shared Resources"

# Create a collaborative read/write folder for a specific AD group
sudo linux-ad-gpo-share add Engineering --mode rw --group "Engineering" --comment "Team Workspace"

# Migrate a legacy [Users] share previously created with --mode rw (preview first!)
sudo linux-ad-gpo-share harden-per-user Users --dry-run
sudo linux-ad-gpo-share harden-per-user Users

# Remove a share definition (keeps data on disk unless --delete-data is passed)
sudo linux-ad-gpo-share remove Shared
```

---

## 2. Selective Folder Redirection (Live SMB3/NFSv4 Bind-Mount)

Best suited for **wired LANs** with reliable connectivity.

### Setup
1. Create the backing share (see above):
   ```bash
   sudo linux-ad-gpo-share add Users --mode per-user --group "Domain Users"
   ```
2. In **Cockpit (`https://<dc>:9090`) → `plasma-gpo`**, open a **User-scope GPO**:
   - Under **Network Shares**, add:
     - Name: `Users`
     - Protocol: `SMB`
     - Source: `//<dc-fqdn>/Users`
     - Mode: `rw`
   - Under **Folder Redirection**:
     - Enable **XDG folder redirection**
     - Backing Share Folder Name: `Users`
     - Keep **Create per-user subfolder** checked (`~/Shares/Users/<username>/`)
     - Select folders (`Desktop`, `Documents`, `Downloads`, `Pictures`, `Music`, `Videos`).
3. Link the GPO to the target User OU and save.

### Runtime behavior
- On workstations, `client/agent/folder_redirection.py` runs kernel `mount --bind` from `/run/linux-ad-gpo/shares/<user>/Users/<user>/<Folder>` onto the user's real localized XDG directory (`~/Documents` or `~/Documentos`).
- `~/.config`, `~/.cache`, and `~/.local` **always remain local**.
- **When disabled or offline:** runs `umount -l` cleanly — **server files are never deleted**, and local disk folders reappear underneath untouched.

---

## 3. Compressed Folder Backup (HTTPS, Zero-Shell, Wi-Fi Safe)

Best suited for **unstable Wi-Fi, laptops, and multi-room labs** where live SMB bind-mounts can stall apps.

### Setup
1. In **Cockpit (`https://<dc>:9090`) → `plasma-gpo`**, open a **User-scope GPO**.
2. Under **Compressed Folder Backup (HTTPS, Offline-Safe)**:
   - Set **Enable automatic HTTPS folder backup** to **Enabled**.
   - Check the folders to protect (`Desktop`, `Documents`, `Downloads`, `Pictures`, `Music`, `Videos`).
3. Ensure workstations run the updated core agent (`client/agent/backup_client.py` + `sync.py`).

### Server storage & security
- Stored at **`/var/lib/linux-ad-gpo/backups/<username>/`** (`0700` dir, `0600` files):
  - `<Folder>.tar.gz` — latest compressed archive
  - `<Folder>.prev.tar.gz` — previous generation rotated before each overwrite
  - `<Folder>.meta.json` — `sha256`, `size`, `file_count`, `updated_at`, `host`
- **Zero SSH / zero shell:** runs entirely over the existing `:8760` HTTPS API authenticated with `agent.token` and trusted domain CA.
- **Anti-wipe protection:** server rejects empty (`0` file) archives overwriting a non-empty backup with `HTTP 409 refusing_empty_overwrite`.
- **Archive safety:** rejects path traversal (`/`, `..`) and escaping symlinks on both upload and extraction.

### Replacing a broken workstation (migration safety)
- When a user logs into a **new workstation** (no local stamp in `/var/cache/linux-ad-gpo/backup-<user>-<Folder>.json`):
  1. `sync.py` runs **pull-before-push first** (before wallpapers/printers/shares) so files appear right after login.
  2. If the network is offline on first login, it skips safely and **never uploads an empty folder**.
  3. `preserve_newer=True` ensures an existing local file with a newer modification time (`mtime`) is never overwritten by an older archive entry.

### Disk quotas (`/etc/linux-ad-gpo/server.conf`)
To prevent backups from filling the DC disk, tune these keys in `/etc/linux-ad-gpo/server.conf` and run `sudo systemctl restart linux-ad-gpo-api`:

| Key | Default | Meaning |
|---|---|---|
| `BACKUP_DIR` | `/var/lib/linux-ad-gpo/backups` | Storage path (put on a separate disk/partition if available) |
| `BACKUP_MAX_MB` | `100` | Max size per single `.tar.gz` folder archive (`HTTP 413`) |
| `BACKUP_MAX_USER_MB` | `200` | Max total bytes per user directory across all folders + `.prev` (`HTTP 507`, `0` = unlimited) |
| `BACKUP_MIN_FREE_MB` | `2048` | Minimum free disk space required to accept uploads (`HTTP 507`, `0` = disabled) |

> **Filesystem note (`btrfs` vs `ext4`/`xfs`):** HTTPS backup quotas are enforced in Python (`backup_store.py`), so they work identically with zero overhead on `ext4`, `xfs`, `btrfs`, and `zfs`. For live SMB `[Users]` redirection, filesystem quotas work best on `ext4`/`xfs`; avoid enabling `btrfs qgroups` on modest hardware due to write/snapshot overhead (prefer a separate partition/subvolume or dedicated file server).
