#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Manage Contract v1 external extensions for linux-ad-gpo.
#
# Usage:
#   linux-ad-gpo-ext list [--json]
#   linux-ad-gpo-ext status [<ext-id>] [--json]
#   sudo linux-ad-gpo-ext install <local-dir|git-url> [-- <install.sh args>]
#   sudo linux-ad-gpo-ext uninstall <ext-id> [--yes] [--purge]
set -euo pipefail

export PYTHONPATH="${LINUX_AD_GPO_SERVER_DIR:-/opt/linux-ad-gpo/server}${PYTHONPATH:+:${PYTHONPATH}}"
exec python3 -m api.ext_manager "$@"
