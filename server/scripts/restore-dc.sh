#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# linux-ad-gpo — Disaster-recovery DC restore helper (Contract v1)

set -euo pipefail

ARCHIVE=""
KEY_FILE=""
DO_INSPECT=0
DO_YES=0

usage() {
    cat << 'EOF_USAGE'
Usage: sudo linux-ad-gpo-restore <backup.tar.gz|backup.tar.gz.enc> [options]

Inspect or restore linux-ad-gpo configuration, inventory, and registered extension
paths from a snapshot created by linux-ad-gpo-backup.

For Samba 4 AD restoration, the script prints the exact official
`samba-tool domain backup restore` command so a live DC is never overwritten blindly.

Options:
  --key-file <path>  Decryption key file for .tar.gz.enc snapshots
  --inspect          Show metadata and contents without modifying the system
  --yes              Skip interactive confirmation prompt
  -h, --help         Show this help and exit
EOF_USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --key-file) KEY_FILE="$2"; shift 2 ;;
        --inspect) DO_INSPECT=1; shift ;;
        --yes|-y) DO_YES=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
        *)
            if [ -z "$ARCHIVE" ]; then ARCHIVE="$1"; shift
            else echo "Unexpected argument: $1" >&2; exit 1
            fi
            ;;
    esac
done

[ -n "$ARCHIVE" ] || { usage >&2; exit 1; }
[ -r "$ARCHIVE" ] || { echo "ERROR: Archive not readable: ${ARCHIVE}" >&2; exit 1; }

WORK_DIR="$(mktemp -d /tmp/gpo_dc_restore_XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT
chmod 0700 "$WORK_DIR"

PLAIN_TAR="$ARCHIVE"
if [[ "$ARCHIVE" == *.enc ]]; then
    PLAIN_TAR="${WORK_DIR}/decrypted.tar.gz"
    if [ -n "$KEY_FILE" ]; then
        [ -r "$KEY_FILE" ] || { echo "ERROR: Key file not readable: ${KEY_FILE}" >&2; exit 1; }
        openssl enc -d -aes-256-cbc -pbkdf2 -in "$ARCHIVE" -out "$PLAIN_TAR" -pass "file:${KEY_FILE}"
    else
        openssl enc -d -aes-256-cbc -pbkdf2 -in "$ARCHIVE" -out "$PLAIN_TAR"
    fi
fi

# Validate archive safety (reject absolute paths or traversal)
if tar -tzf "$PLAIN_TAR" | grep -qE '(^/|\.\./|/\.\.$|^\.\.$)'; then
    echo "ERROR: Unsafe path detected inside backup archive." >&2
    exit 1
fi

tar -C "$WORK_DIR" -xzf "$PLAIN_TAR"

if [ "$DO_INSPECT" = "1" ]; then
    echo "==> Metadata:"
    [ -f "${WORK_DIR}/meta.json" ] && cat "${WORK_DIR}/meta.json" || echo "(no meta.json)"
    echo "==> Samba snapshots:"
    ls -lh "${WORK_DIR}"/samba/*.tar.* 2>/dev/null || echo "(none)"
    echo "==> Extension paths:"
    [ -f "${WORK_DIR}/extras/paths.txt" ] && cat "${WORK_DIR}/extras/paths.txt" || echo "(none)"
    exit 0
fi

[ "${EUID:-$(id -u)}" -eq 0 ] || { echo "ERROR: Run with sudo." >&2; exit 1; }

if [ "$DO_YES" != "1" ]; then
    echo "This will restore /etc/linux-ad-gpo, inventory, and any extension paths in:"
    [ -f "${WORK_DIR}/extras/paths.txt" ] && sed 's/^/  - /' "${WORK_DIR}/extras/paths.txt"
    read -r -p "Continue? [y/N] " _ans
    case "$_ans" in y|Y|yes|YES) ;; *) echo "Aborted."; exit 0 ;; esac
fi

if [ -d "${WORK_DIR}/system/etc-linux-ad-gpo" ]; then
    cp -a "${WORK_DIR}/system/etc-linux-ad-gpo/." /etc/linux-ad-gpo/
    echo "✔ Restored /etc/linux-ad-gpo"
fi
if [ -d "${WORK_DIR}/system/inventory" ]; then
    install -d -m 0750 -o root -g linux-ad-gpo /var/lib/linux-ad-gpo/inventory 2>/dev/null || mkdir -p /var/lib/linux-ad-gpo/inventory
    cp -a "${WORK_DIR}/system/inventory/." /var/lib/linux-ad-gpo/inventory/
    echo "✔ Restored /var/lib/linux-ad-gpo/inventory"
fi
if [ -f "${WORK_DIR}/extras/paths.txt" ]; then
    while IFS= read -r ep || [ -n "$ep" ]; do
        [ -n "$ep" ] || continue
        rel="${ep#/}"
        src="${WORK_DIR}/extras/${rel}"
        [ -e "$src" ] || continue
        mkdir -p "$(dirname "$ep")"
        cp -a "$src" "$(dirname "$ep")/"
        echo "✔ Restored ${ep}"
    done < "${WORK_DIR}/extras/paths.txt"
fi

SAMBA_TAR="$(ls -1 "${WORK_DIR}"/samba/*.tar.* 2>/dev/null | head -n 1 || true)"
if [ -n "$SAMBA_TAR" ]; then
    echo ""
    echo "==> Samba 4 AD snapshot found inside archive."
    echo "To restore Samba AD on a CLEAN recovery host, extract it and run:"
    echo "  samba-tool domain backup restore --backup-file=<samba-backup.tar.bz2> \\"
    echo "    --targetdir=/var/lib/samba --newservername=<NEW_DC_NAME> --site=Default-First-Site-Name"
fi

systemctl try-restart linux-ad-gpo-api.service >/dev/null 2>&1 || true
echo "✔ Restore complete."
