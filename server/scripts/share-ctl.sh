#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Manage decoupled Samba shares under /etc/samba/shares.d/*.conf -> /etc/samba/shares.conf.
#
# Usage:
#   linux-ad-gpo-share list
#   linux-ad-gpo-share add <name> [--mode ro|rw|per-user|home] [--group "Domain Users"] [--comment "..."]
#   linux-ad-gpo-share harden-per-user <name> [--group "Domain Users"] [--dry-run] [--no-reload]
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

parser = argparse.ArgumentParser(
    prog="linux-ad-gpo-share",
    description=(
        "Manage decoupled Samba file shares under /etc/samba/shares.d/ with POSIX + Windows NTACL inheritance.\n"
        "Note: Samba recommends a dedicated domain member file server for production; using shares on an AD DC\n"
        "is strictly an opt-in fallback for small single-server deployments."
    ),
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog=(
        "Examples:\n"
        "  sudo linux-ad-gpo-share list\n"
        "  sudo linux-ad-gpo-share add Users --mode per-user --group \"Domain Users\" --comment \"User Folders\"\n"
        "  sudo linux-ad-gpo-share harden-per-user Users --group \"Domain Users\"\n"
        "  sudo linux-ad-gpo-share add Shared --mode ro --group \"Domain Users\"\n"
        "  sudo linux-ad-gpo-share remove Shared\n"
        "  sudo linux-ad-gpo-share rebuild\n\n"
        "See also: man linux-ad-gpo(8)"
    ),
)
sub = parser.add_subparsers(dest="cmd", required=True)

sub.add_parser("list", help="List managed shares in /etc/samba/shares.d/")
sub.add_parser("rebuild", help="Rebuild /etc/samba/shares.conf from shares.d/ and reload Samba")

p_add = sub.add_parser("add", help="Create or update a confined Samba share under /srv/samba/shares/<name>")
p_add.add_argument("name", help="Share name (alphanumeric, -, _, .)")
p_add.add_argument(
    "--mode",
    choices=["ro", "rw", "per-user", "home"],
    default="rw",
    help="Access mode for --group: ro, rw, or per-user (alias: home) for isolated user folders (default: rw)",
)
p_add.add_argument("--group", default="Domain Users", help="AD group granted access (default: 'Domain Users')")
p_add.add_argument("--comment", default="", help="Optional Samba share description")
p_add.add_argument("--no-acls", action="store_true", help="Skip POSIX/NTACL setup on the share directory")
p_add.add_argument("--no-reload", action="store_true", help="Do not reload samba-ad-dc after writing config")

p_harden = sub.add_parser(
    "harden-per-user",
    help="Migrate an existing share (e.g. legacy Users share) to strict per-user CREATOR-OWNER isolation",
)
p_harden.add_argument("name", help="Existing share name to harden")
p_harden.add_argument("--group", default=None, help="Override AD group granted traverse/create access")
p_harden.add_argument("--comment", default=None, help="Override share description")
p_harden.add_argument("--dry-run", action="store_true", help="Report subdirectories that would be hardened without changing anything")
p_harden.add_argument("--no-acls", action="store_true", help="Skip POSIX/NTACL updates (config rewrite only)")
p_harden.add_argument("--no-reload", action="store_true", help="Do not reload samba-ad-dc after writing config")

p_rm = sub.add_parser("remove", help="Remove a managed Samba share definition")
p_rm.add_argument("name", help="Share name to remove")
p_rm.add_argument("--delete-data", action="store_true", help="Also delete /srv/samba/shares/<name> data on disk")
p_rm.add_argument("--no-reload", action="store_true", help="Do not reload samba-ad-dc after removal")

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
    elif args.cmd == "harden-per-user":
        res = store.harden_per_user_share(
            args.name,
            group=args.group,
            comment=args.comment,
            apply_acls=not args.no_acls,
            reload_smb=not args.no_reload,
            dry_run=args.dry_run,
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
