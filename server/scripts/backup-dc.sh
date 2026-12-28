#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# linux-ad-gpo — Disaster-recovery DC backup tool (Contract v1)
#
# Backs up:
#   - Samba 4 AD DC databases & SYSVOL (via `samba-tool domain backup offline`)
#   - /etc/linux-ad-gpo (server.conf, tokens.d/, extensions.d/, pki/, backup-include.d/)
#   - /var/lib/linux-ad-gpo/inventory (lightweight host JSON inventory)
#   - Any paths listed in /etc/linux-ad-gpo/backup-include.d/*.list (extensions)
#
# Does NOT include large user file shares or /var/lib/linux-ad-gpo/backups unless
# explicitly requested with --include-user-backups.
# Typical size: 5–20 MB compressed. Supports AES-256 encryption and optional rclone upload.

set -euo pipefail

CONF_FILE="${LINUX_AD_GPO_CONF:-/etc/linux-ad-gpo/server.conf}"
INCLUDE_DIR="${LINUX_AD_GPO_BACKUP_INCLUDE_DIR:-/etc/linux-ad-gpo/backup-include.d}"
BACKUP_OUT_DIR="/var/backups/linux-ad-gpo"
KEEP_COUNT=14
KEY_FILE=""
RCLONE_REMOTE=""
INCLUDE_USER_BACKUPS=0
ALLOW_UNENCRYPTED_UPLOAD=0
DO_LIST=0
DO_DRY_RUN=0
DO_INSTALL_TIMER=0
DO_UNINSTALL_TIMER=0
TIMER_ON_CALENDAR="*-*-* 03:00:00"

if [ -r "$CONF_FILE" ]; then
    _val() { awk -F= -v k="$1" '$1==k{sub(/^[^=]*=/,""); gsub(/^["'\'']|["'\'']$/,""); print; exit}' "$CONF_FILE" 2>/dev/null || true; }
    _d=$(_val BACKUP_DC_DIR); [ -n "$_d" ] && BACKUP_OUT_DIR="$_d"
    _k=$(_val BACKUP_DC_KEEP); [ -n "$_k" ] && KEEP_COUNT="$_k"
    _kf=$(_val BACKUP_DC_KEY_FILE); [ -n "$_kf" ] && KEY_FILE="$_kf"
    _rc=$(_val BACKUP_DC_RCLONE_REMOTE); [ -n "$_rc" ] && RCLONE_REMOTE="$_rc"
    _cal=$(_val BACKUP_DC_SCHEDULE); [ -n "$_cal" ] && TIMER_ON_CALENDAR="$_cal"
fi

usage() {
    cat << 'EOF_USAGE'
Usage: sudo linux-ad-gpo-backup [options]

Create a compact, recovery-ready snapshot of Samba 4 AD, linux-ad-gpo config,
and any registered extension paths (/etc/linux-ad-gpo/backup-include.d/*.list).

Options:
  --out-dir <path>             Output directory (default: /var/backups/linux-ad-gpo)
  --keep <N>                   Keep last N snapshots (default: 14)
  --key-file <path>            Encrypt snapshot with OpenSSL AES-256-CBC (PBKDF2)
  --rclone-remote <remote>     Upload encrypted snapshot via rclone (e.g. gdrive:ad-backups)
  --allow-unencrypted-upload   Permit rclone upload without --key-file (NOT recommended)
  --include-user-backups       Also include /var/lib/linux-ad-gpo/backups (can be large!)
  --dry-run                    Show what would be backed up without writing files
  --list                       List existing snapshots in --out-dir
  --install-timer              Install daily systemd timer (default: 03:00 local)
  --uninstall-timer            Remove systemd timer & service
  -h, --help                   Show this help and exit

Optional /etc/linux-ad-gpo/server.conf keys:
  BACKUP_DC_DIR, BACKUP_DC_KEEP, BACKUP_DC_KEY_FILE, BACKUP_DC_RCLONE_REMOTE, BACKUP_DC_SCHEDULE
EOF_USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --out-dir) BACKUP_OUT_DIR="$2"; shift 2 ;;
        --keep) KEEP_COUNT="$2"; shift 2 ;;
        --key-file) KEY_FILE="$2"; shift 2 ;;
        --rclone-remote) RCLONE_REMOTE="$2"; shift 2 ;;
        --allow-unencrypted-upload) ALLOW_UNENCRYPTED_UPLOAD=1; shift ;;
        --include-user-backups) INCLUDE_USER_BACKUPS=1; shift ;;
        --dry-run) DO_DRY_RUN=1; shift ;;
        --list) DO_LIST=1; shift ;;
        --install-timer) DO_INSTALL_TIMER=1; shift ;;
        --uninstall-timer) DO_UNINSTALL_TIMER=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done

collect_extra_paths() {
    [ -d "$INCLUDE_DIR" ] || return 0
    local lf line
    for lf in "$INCLUDE_DIR"/*.list; do
        [ -f "$lf" ] || continue
        while IFS= read -r line || [ -n "$line" ]; do
            line="${line%%#*}"
            line="$(printf '%s' "$line" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
            [ -n "$line" ] || continue
            # Safety: absolute paths only, reject traversal segments
            case "$line" in
                /*) ;;
                *) continue ;;
            esac
            case "$line" in
                */../*|*/..|..) continue ;;
            esac
            printf '%s\n' "$line"
        done < "$lf"
    done | sort -u
}

if [ "$DO_LIST" = "1" ]; then
    if [ ! -d "$BACKUP_OUT_DIR" ]; then
        echo "No backup directory yet: ${BACKUP_OUT_DIR}"
        exit 0
    fi
    ls -lh "${BACKUP_OUT_DIR}"/dc-backup-*.tar.gz* 2>/dev/null || echo "No snapshots found in ${BACKUP_OUT_DIR}."
    exit 0
fi

[ "${EUID:-$(id -u)}" -eq 0 ] || { echo "ERROR: Run with sudo." >&2; exit 1; }

if [ "$DO_UNINSTALL_TIMER" = "1" ]; then
    systemctl disable --now linux-ad-gpo-backup.timer >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/linux-ad-gpo-backup.timer /etc/systemd/system/linux-ad-gpo-backup.service
    systemctl daemon-reload
    echo "✔ Removed linux-ad-gpo-backup.timer"
    exit 0
fi

if [ "$DO_INSTALL_TIMER" = "1" ]; then
    SCRIPT_SELF="$(readlink -f "${BASH_SOURCE[0]}")"
    cat > /etc/systemd/system/linux-ad-gpo-backup.service << EOF_SVC
[Unit]
Description=linux-ad-gpo Disaster Recovery DC Backup
After=network-online.target samba-ad-dc.service

[Service]
Type=oneshot
ExecStart=${SCRIPT_SELF}
EOF_SVC
    cat > /etc/systemd/system/linux-ad-gpo-backup.timer << EOF_TMR
[Unit]
Description=Daily linux-ad-gpo DC Backup Timer

[Timer]
OnCalendar=${TIMER_ON_CALENDAR}
Persistent=true
RandomizedDelaySec=5m

[Install]
WantedBy=timers.target
EOF_TMR
    systemctl daemon-reload
    systemctl enable --now linux-ad-gpo-backup.timer
    echo "✔ Enabled linux-ad-gpo-backup.timer (${TIMER_ON_CALENDAR})"
    exit 0
fi

HOST_SHORT="$(hostname -s 2>/dev/null || hostname | cut -d. -f1)"
STAMP="$(date +%Y%m%d-%H%M%S)"
STAGE_DIR="$(mktemp -d /tmp/gpo_dc_backup_XXXXXX)"
trap 'rm -rf "$STAGE_DIR"' EXIT
chmod 0700 "$STAGE_DIR"

EXTRA_PATHS=()
while IFS= read -r p; do
    [ -n "$p" ] && EXTRA_PATHS+=("$p")
done < <(collect_extra_paths)

if [ "$DO_DRY_RUN" = "1" ]; then
    echo "Dry run — would write snapshot to: ${BACKUP_OUT_DIR}/dc-backup-${HOST_SHORT}-${STAMP}.tar.gz$([ -n "$KEY_FILE" ] && echo ".enc" || true)"
    echo "Core paths: /etc/linux-ad-gpo, /var/lib/linux-ad-gpo/inventory$([ "$INCLUDE_USER_BACKUPS" = "1" ] && echo ", /var/lib/linux-ad-gpo/backups" || true)"
    echo "Samba AD: $(command -v samba-tool >/dev/null 2>&1 && echo "samba-tool domain backup offline" || echo "samba-tool not found (skipped)")"
    if [ "${#EXTRA_PATHS[@]}" -gt 0 ]; then
        echo "Extension paths (backup-include.d):"
        printf '  - %s\n' "${EXTRA_PATHS[@]}"
    else
        echo "Extension paths: (none)"
    fi
    [ -n "$KEY_FILE" ] && echo "Encryption: AES-256-CBC PBKDF2 (key file: ${KEY_FILE})" || echo "Encryption: disabled"
    [ -n "$RCLONE_REMOTE" ] && echo "rclone remote: ${RCLONE_REMOTE}" || echo "rclone remote: (none)"
    exit 0
fi

install -d -m 0700 -o root -g root "$BACKUP_OUT_DIR"
mkdir -p "${STAGE_DIR}/samba" "${STAGE_DIR}/system" "${STAGE_DIR}/extras"

# 1. Metadata
cat > "${STAGE_DIR}/meta.json" << EOF_META
{
  "host": "${HOST_SHORT}",
  "created_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "include_user_backups": $([ "$INCLUDE_USER_BACKUPS" = "1" ] && echo "true" || echo "false"),
  "samba_backup": $(command -v samba-tool >/dev/null 2>&1 && echo "true" || echo "false")
}
EOF_META

# 2. Samba 4 AD DC offline backup (safe TDB snapshot, no downtime or password required)
if command -v samba-tool >/dev/null 2>&1 && [ -d /var/lib/samba/private ]; then
    echo "==> Creating Samba 4 AD snapshot..."
    samba-tool domain backup offline --targetdir="${STAGE_DIR}/samba" >/dev/null
fi

# 3. Core linux-ad-gpo configuration & inventory
[ -d /etc/linux-ad-gpo ] && cp -a /etc/linux-ad-gpo "${STAGE_DIR}/system/etc-linux-ad-gpo"
[ -d /var/lib/linux-ad-gpo/inventory ] && cp -a /var/lib/linux-ad-gpo/inventory "${STAGE_DIR}/system/inventory"
if [ "$INCLUDE_USER_BACKUPS" = "1" ] && [ -d /var/lib/linux-ad-gpo/backups ]; then
    echo "==> Including /var/lib/linux-ad-gpo/backups..."
    cp -a /var/lib/linux-ad-gpo/backups "${STAGE_DIR}/system/user-backups"
fi

# 4. Registered Contract v1 extension paths (backup-include.d/*.list)
if [ "${#EXTRA_PATHS[@]}" -gt 0 ]; then
    echo "==> Including ${#EXTRA_PATHS[@]} extension path(s)..."
    MANIFEST_EXT="${STAGE_DIR}/extras/paths.txt"
    : > "$MANIFEST_EXT"
    for ep in "${EXTRA_PATHS[@]}"; do
        [ -e "$ep" ] || continue
        rel="${ep#/}"
        mkdir -p "${STAGE_DIR}/extras/$(dirname "$rel")"
        cp -a "$ep" "${STAGE_DIR}/extras/${rel}"
        printf '%s\n' "$ep" >> "$MANIFEST_EXT"
    done
fi

# 5. Pack archive (mode 0600 root:root)
OUT_TAR="${BACKUP_OUT_DIR}/dc-backup-${HOST_SHORT}-${STAMP}.tar.gz"
tar -C "$STAGE_DIR" -czf "$OUT_TAR" .
chmod 0600 "$OUT_TAR"
chown root:root "$OUT_TAR"
FINAL_FILE="$OUT_TAR"

# 6. Optional AES-256-CBC encryption
if [ -n "$KEY_FILE" ]; then
    [ -r "$KEY_FILE" ] || { rm -f "$OUT_TAR"; echo "ERROR: Key file not readable: ${KEY_FILE}" >&2; exit 1; }
    OUT_ENC="${OUT_TAR}.enc"
    openssl enc -aes-256-cbc -pbkdf2 -salt -in "$OUT_TAR" -out "$OUT_ENC" -pass "file:${KEY_FILE}"
    chmod 0600 "$OUT_ENC"
    chown root:root "$OUT_ENC"
    rm -f "$OUT_TAR"
    FINAL_FILE="$OUT_ENC"
fi

SIZE_H="$(du -h "$FINAL_FILE" | awk '{print $1}')"
echo "✔ Backup created: ${FINAL_FILE} (${SIZE_H})"

# 7. Prune old snapshots beyond KEEP_COUNT
if [ "$KEEP_COUNT" -gt 0 ] 2>/dev/null; then
    mapfile -t OLD_FILES < <(ls -1t "${BACKUP_OUT_DIR}"/dc-backup-*.tar.gz* 2>/dev/null | tail -n +"$((KEEP_COUNT + 1))" || true)
    for oldf in "${OLD_FILES[@]}"; do
        [ -f "$oldf" ] && rm -f "$oldf"
    done
fi

# 8. Optional rclone upload (refuses unencrypted cloud upload unless explicitly forced)
if [ -n "$RCLONE_REMOTE" ]; then
    if [ -z "$KEY_FILE" ] && [ "$ALLOW_UNENCRYPTED_UPLOAD" != "1" ]; then
        echo "ERROR: Refusing to upload unencrypted AD backup to ${RCLONE_REMOTE}. Set BACKUP_DC_KEY_FILE / --key-file." >&2
        exit 2
    fi
    if command -v rclone >/dev/null 2>&1; then
        echo "==> Uploading snapshot to ${RCLONE_REMOTE}..."
        rclone copy "$FINAL_FILE" "$RCLONE_REMOTE"
        echo "✔ Uploaded to ${RCLONE_REMOTE}"
    else
        echo "WARNING: rclone not installed; snapshot kept locally only." >&2
    fi
fi
