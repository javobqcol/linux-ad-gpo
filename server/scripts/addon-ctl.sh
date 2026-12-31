#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Enable or disable optional Cockpit addons (gpo-wizard, client-deploy, server-ops) without touching Core plugins.
#
# Usage:
#   linux-ad-gpo-addon list
#   linux-ad-gpo-addon enable <gpo-wizard|client-deploy|server-ops>
#   linux-ad-gpo-addon disable <gpo-wizard|client-deploy|server-ops>
set -euo pipefail

ADDONS_ROOT="${LINUX_AD_GPO_ADDONS_DIR:-/opt/linux-ad-gpo/cockpit-addons}"
COCKPIT_ROOT="${LINUX_AD_GPO_COCKPIT_DIR:-/usr/share/cockpit}"
ALLOWED_ADDONS=(gpo-wizard client-deploy server-ops)

is_allowed_addon() {
    local cand="$1" item
    for item in "${ALLOWED_ADDONS[@]}"; do
        [ "$item" = "$cand" ] && return 0
    done
    return 1
}

usage() {
    cat << 'EOF_USAGE'
Usage: linux-ad-gpo-addon <command> [addon]

Enable or disable optional Cockpit addons staged in /opt/linux-ad-gpo/cockpit-addons/
without modifying Core plugins (ad-directory, plasma-gpo).

Commands:
  list                Show available optional addons and enabled state (JSON)
  enable <addon>      Symlink addon into /usr/share/cockpit/<addon>
  disable <addon>     Remove addon symlink from /usr/share/cockpit/<addon>
  -h, --help          Show this help and exit

Available addons:
  gpo-wizard          Guided starter-policy wizard
  client-deploy       Remote SSH workstation deployer & upgrade manager
  server-ops          DC backups, replica DC, and file server provisioner

Examples:
  linux-ad-gpo-addon list
  sudo linux-ad-gpo-addon enable gpo-wizard
  sudo linux-ad-gpo-addon enable client-deploy
  sudo linux-ad-gpo-addon disable gpo-wizard

See also: man linux-ad-gpo(8)
EOF_USAGE
}

cmd="${1:-list}"
case "$cmd" in
    -h|--help|help)
        usage
        exit 0
        ;;
    list)
        python3 - "$ADDONS_ROOT" "$COCKPIT_ROOT" "${ALLOWED_ADDONS[@]}" << 'PYLIST'
import json, os, sys
addons_root, cockpit_root = sys.argv[1], sys.argv[2]
out = []
for name in sys.argv[3:]:
    src = os.path.join(addons_root, name)
    dst = os.path.join(cockpit_root, name)
    out.append({
        "id": name,
        "available": os.path.isdir(src),
        "enabled": os.path.exists(dst) or os.path.islink(dst),
    })
print(json.dumps(out, indent=2))
PYLIST
        ;;
    enable)
        addon="${2:-}"
        if ! is_allowed_addon "$addon"; then
            echo "Error: unknown optional addon '${addon}'. Valid: ${ALLOWED_ADDONS[*]}" >&2
            exit 2
        fi
        src="${ADDONS_ROOT}/${addon}"
        dst="${COCKPIT_ROOT}/${addon}"
        if [ ! -d "$src" ]; then
            echo "Error: addon source not found at ${src}" >&2
            exit 1
        fi
        mkdir -p "$COCKPIT_ROOT"
        if [ -e "$dst" ] && [ ! -L "$dst" ]; then
            rm -rf "$dst"
        fi
        ln -sfn "$src" "$dst"
        echo "{\"ok\": true, \"addon\": \"${addon}\", \"enabled\": true}"
        ;;
    disable)
        addon="${2:-}"
        if ! is_allowed_addon "$addon"; then
            echo "Error: unknown optional addon '${addon}'. Valid: ${ALLOWED_ADDONS[*]}" >&2
            exit 2
        fi
        dst="${COCKPIT_ROOT}/${addon}"
        if [ -L "$dst" ] || [ -d "$dst" ]; then
            rm -rf "$dst"
        fi
        echo "{\"ok\": true, \"addon\": \"${addon}\", \"enabled\": false}"
        ;;
    *)
        echo "Usage: linux-ad-gpo-addon {list|enable|disable} [gpo-wizard|client-deploy|server-ops]" >&2
        exit 2
        ;;
esac
