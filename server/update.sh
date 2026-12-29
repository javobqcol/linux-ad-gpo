#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Safe in-place updater for an already-installed linux-ad-gpo server.
# Updates API package, CLI helpers, client deploy bundle, Cockpit plugins/addons,
# and man pages, then restarts linux-ad-gpo-api — WITHOUT touching Samba, AD data,
# GPOs, PKI certificates, server.conf, or extension tokens.

set -euo pipefail

SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SERVER_DIR}/.." && pwd)"
DO_PULL=0

usage() {
    cat << 'EOF_USAGE'
Usage: sudo ./server/update.sh [--pull]

Sync the current git checkout of linux-ad-gpo into the installed system paths
(/opt/linux-ad-gpo, /usr/share/cockpit, /usr/local/bin) and restart services.

Options:
  --pull     Run `git pull --ff-only` before applying the update
  -h, --help Show this help and exit
EOF_USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --pull) DO_PULL=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done

[ "${EUID:-$(id -u)}" -eq 0 ] || { echo "ERROR: Run with sudo." >&2; exit 1; }

if [ "$DO_PULL" = "1" ]; then
    echo "==> Pulling latest changes (git pull --ff-only)..."
    git -C "$REPO_DIR" pull --ff-only
fi

# Reuse _install_cockpit_bundle helper from module 03
# shellcheck source=/dev/null
source "${SERVER_DIR}/modules/03-cockpit-plugins.sh"

echo "==> Updating linux-ad-gpo Core API (/opt/linux-ad-gpo/server/)..."
install -d -m 0755 /opt/linux-ad-gpo/server/api
install -m 0644 -o root -g root "${SERVER_DIR}/__init__.py" /opt/linux-ad-gpo/server/__init__.py
for pyf in "${SERVER_DIR}"/api/*.py; do
    install -m 0644 -o root -g root "$pyf" "/opt/linux-ad-gpo/server/api/$(basename "$pyf")"
done

echo "==> Updating CLI helpers (/usr/local/bin/)..."
install -d -m 0755 /etc/linux-ad-gpo/backup-include.d
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/token-ctl.sh" /usr/local/bin/linux-ad-gpo-token
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/share-ctl.sh" /usr/local/bin/linux-ad-gpo-share
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/ext-ctl.sh" /usr/local/bin/linux-ad-gpo-ext
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/addon-ctl.sh" /usr/local/bin/linux-ad-gpo-addon
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/backup-dc.sh" /usr/local/bin/linux-ad-gpo-backup
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/restore-dc.sh" /usr/local/bin/linux-ad-gpo-restore
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/add-replica-dc.sh" /usr/local/bin/linux-ad-gpo-add-replica
install -m 0755 -o root -g root "${SERVER_DIR}/scripts/add-file-server.sh" /usr/local/bin/linux-ad-gpo-add-fileserver

echo "==> Updating client deploy bundle (/opt/linux-ad-gpo/client/)..."
if [ -f "${REPO_DIR}/client/deploy.sh" ]; then
    install -d -m 0755 /opt/linux-ad-gpo/client/lib /opt/linux-ad-gpo/client/agent
    install -m 0755 -o root -g root "${REPO_DIR}/client/deploy.sh" /opt/linux-ad-gpo/client/deploy.sh
    for cf in "${REPO_DIR}"/client/lib/*.sh; do
        [ -f "$cf" ] || continue
        install -m 0644 -o root -g root "$cf" "/opt/linux-ad-gpo/client/lib/$(basename "$cf")"
    done
    for cf in "${REPO_DIR}"/client/agent/*.py; do
        [ -f "$cf" ] || continue
        install -m 0644 -o root -g root "$cf" "/opt/linux-ad-gpo/client/agent/$(basename "$cf")"
    done
fi

echo "==> Updating Core Cockpit plugins (/usr/share/cockpit/)..."
for plugin in ad-directory plasma-gpo; do
    if [ -d "${SERVER_DIR}/cockpit/${plugin}" ]; then
        _install_cockpit_bundle "${SERVER_DIR}/cockpit/${plugin}" "/usr/share/cockpit/${plugin}"
    fi
done

echo "==> Updating Optional Cockpit addons (/opt/linux-ad-gpo/cockpit-addons/)..."
install -d -m 0755 /opt/linux-ad-gpo/cockpit-addons
for plugin in gpo-wizard client-deploy server-ops; do
    if [ -d "${SERVER_DIR}/cockpit/${plugin}" ]; then
        _install_cockpit_bundle "${SERVER_DIR}/cockpit/${plugin}" "/opt/linux-ad-gpo/cockpit-addons/${plugin}"
    fi
done

if [ -f "${REPO_DIR}/docs/man/linux-ad-gpo.8" ]; then
    install -d -m 0755 /usr/local/share/man/man8
    install -m 0644 -o root -g root "${REPO_DIR}/docs/man/linux-ad-gpo.8" /usr/local/share/man/man8/linux-ad-gpo.8
    if command -v mandb >/dev/null 2>&1; then
        mandb -q /usr/local/share/man >/dev/null 2>&1 || true
    fi
fi

echo "==> Restarting linux-ad-gpo-api.service (Samba/AD untouched)..."
systemctl restart linux-ad-gpo-api.service
systemctl try-restart cockpit.service >/dev/null 2>&1 || true

# Quick health check
GPO_API_PORT="8760"
GPO_API_TLS="1"
if [ -r /etc/linux-ad-gpo/server.conf ]; then
    # shellcheck source=/dev/null
    source /etc/linux-ad-gpo/server.conf
fi
SCHEME="https"
[ "${GPO_API_TLS:-1}" = "0" ] && SCHEME="http"
sleep 1
echo "==> Health check:"
curl -sk --max-time 5 "${SCHEME}://127.0.0.1:${GPO_API_PORT:-8760}/api/v1/health" && echo ""
echo "✔ Update complete. Hard-refresh Cockpit (Ctrl+Shift+R) if open."
