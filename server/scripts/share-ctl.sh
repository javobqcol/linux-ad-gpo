#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Manage decoupled Samba shares under /etc/samba/shares.d/*.conf -> /etc/samba/shares.conf.
#
# Usage:
#   linux-ad-gpo-share list
#   linux-ad-gpo-share add <name> [--mode ro|rw] [--group "Domain Users"] [--comment "..."]
#   linux-ad-gpo-share remove <name> [--delete-data]
#   linux-ad-gpo-share rebuild
set -euo pipefail

APP_ROOT="${LINUX_AD_GPO_APP_ROOT:-/opt/linux-ad-gpo}"
SHARES_D="${LINUX_AD_GPO_SHARES_D:-/etc/samba/shares.d}"
SHARES_CONF="${LINUX_AD_GPO_SHARES_CONF:-/etc/samba/shares.conf}"
SHARES_DATA_ROOT="${LINUX_AD_GPO_SHARES_ROOT:-/srv/samba/shares}"

if [ ! -d "${APP_ROOT}/server/api" ]; then
    SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
    CAND_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
    if [ -d "${CAND_ROOT}/server/api" ]; then
        APP_ROOT="$CAND_ROOT"
    fi
fi

export PYTHONPATH="${APP_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

python3 - "$SHARES_D" "$SHARES_CONF" "$SHARES_DATA_ROOT" "$@" << 'PYSHR'
import argparse
import json
import sys

from server.api.shares_store import SambaShareStore

shares_d, shares_conf, data_root = sys.argv[1:4]
store = SambaShareStore(shares_d=shares_d, shares_conf=shares_conf, data_root=data_root)

parser = argparse.ArgumentParser(prog="linux-ad-gpo-share")
sub = parser.add_subparsers(dest="cmd", required=True)

sub.add_parser("list", help="List managed shares in shares.d/")
sub.add_parser("rebuild", help="Rebuild shares.conf from shares.d/ and reload Samba")

p_add = sub.add_parser("add", help="Create or update a confined Samba share")
p_add.add_argument("name")
p_add.add_argument("--mode", choices=["ro", "rw"], default="rw")
p_add.add_argument("--group", default="Domain Users")
p_add.add_argument("--comment", default="")
p_add.add_argument("--no-acls", action="store_true")
p_add.add_argument("--no-reload", action="store_true")

p_rm = sub.add_parser("remove", help="Remove a managed Samba share")
p_rm.add_argument("name")
p_rm.add_argument("--delete-data", action="store_true")
p_rm.add_argument("--no-reload", action="store_true")

args = parser.parse_args(sys.argv[4:])

try:
    if args.cmd == "list":
        print(json.dumps(store.list_shares(), indent=2))
    elif args.cmd == "rebuild":
        out = store.rebuild_include()
        reloaded = store.reload_samba()
        print(json.dumps({"ok": True, "file": str(out), "reloaded": reloaded}))
    elif args.cmd == "add":
        res = store.add_share(
            args.name,
            mode=args.mode,
            group=args.group,
            comment=args.comment,
            apply_acls=not args.no_acls,
            reload_smb=not args.no_reload,
        )
        print(json.dumps(res, indent=2))
    elif args.cmd == "remove":
        res = store.remove_share(
            args.name,
            delete_data=args.delete_data,
            reload_smb=not args.no_reload,
        )
        print(json.dumps(res, indent=2))
except ValueError as exc:
    sys.stderr.write(f"Error: {exc}\n")
    sys.exit(2)
PYSHR
