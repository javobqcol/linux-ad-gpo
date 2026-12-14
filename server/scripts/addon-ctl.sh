#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Enable or disable optional Cockpit addons (gpo-wizard, client-deploy) without touching Core plugins.
#
# Usage:
#   linux-ad-gpo-addon list
#   linux-ad-gpo-addon enable <gpo-wizard|client-deploy>
#   linux-ad-gpo-addon disable <gpo-wizard|client-deploy>
set -euo pipefail

ADDONS_ROOT="${LINUX_AD_GPO_ADDONS_DIR:-/opt/linux-ad-gpo/cockpit-addons}"
COCKPIT_ROOT="${LINUX_AD_GPO_COCKPIT_DIR:-/usr/share/cockpit}"
ALLOWED_ADDONS=(gpo-wizard client-deploy)

is_allowed_addon() {
    local cand="$1" item
    for item in "${ALLOWED_ADDONS[@]}"; do
        [ "$item" = "$cand" ] && return 0
    done
    return 1
}

cmd="${1:-list}"
case "$cmd" in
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
        echo "Usage: linux-ad-gpo-addon {list|enable|disable} [gpo-wizard|client-deploy]" >&2
        exit 2
        ;;
esac
