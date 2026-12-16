#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Manage role-scoped API tokens under /etc/linux-ad-gpo/tokens.d/ (Contract v1).
#
# Usage:
#   linux-ad-gpo-token create <token-id> <agent|extension:read|admin> [--out <file>]
#   linux-ad-gpo-token list
#   linux-ad-gpo-token revoke <token-id>
set -euo pipefail

APP_ROOT="${LINUX_AD_GPO_APP_ROOT:-/opt/linux-ad-gpo}"
TOKENS_DIR="${LINUX_AD_GPO_TOKENS_DIR:-/etc/linux-ad-gpo/tokens.d}"

if [ ! -d "${APP_ROOT}/server/api" ]; then
    SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
    CAND_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
    if [ -d "${CAND_ROOT}/server/api" ]; then
        APP_ROOT="$CAND_ROOT"
    fi
fi

export PYTHONPATH="${APP_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

python3 - "$TOKENS_DIR" "$@" << 'PYTOK'
import argparse
import json
import os
import sys
from pathlib import Path

from server.api.tokens import TokenStore, VALID_ROLES

tokens_dir = Path(sys.argv[1])
parser = argparse.ArgumentParser(
    prog="linux-ad-gpo-token",
    description="Manage role-scoped Core API tokens under /etc/linux-ad-gpo/tokens.d/ (Contract v1).",
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog=(
        "Roles:\n"
        "  agent           Workstation agents (/api/v1/gpo, wallpapers, user photo, POST inventory)\n"
        "  extension:read  Contract v1 extensions (read directory, inventory, user photo, extensions)\n"
        "  admin           Full administrative API access\n\n"
        "Examples:\n"
        "  sudo linux-ad-gpo-token list\n"
        "  sudo linux-ad-gpo-token create agent-fleet agent --out /etc/linux-ad-gpo/agent.token\n"
        "  sudo linux-ad-gpo-token create ext-monitor extension:read --out /etc/my-ext/core.token\n"
        "  sudo linux-ad-gpo-token revoke ext-monitor\n\n"
        "See also: man linux-ad-gpo(8)"
    ),
)
sub = parser.add_subparsers(dest="cmd", required=True)

sub.add_parser("list", help="List all token metadata (IDs, roles, status; never prints secrets)")

p_create = sub.add_parser("create", help="Create a new role-scoped token")
p_create.add_argument("id", help="Unique token identifier (e.g. agent-default, ext-monitor)")
p_create.add_argument("role", choices=sorted(VALID_ROLES), help="Role scope to grant")
p_create.add_argument("--out", default="", metavar="PATH", help="Write plaintext token to PATH (mode 0600) instead of stdout")

p_revoke = sub.add_parser("revoke", help="Disable an existing token without deleting its audit trail")
p_revoke.add_argument("id", help="Token identifier to revoke")

args = parser.parse_args(sys.argv[2:])
store = TokenStore(tokens_dir)

if args.cmd == "list":
    recs = store.load_all()
    print(json.dumps([
        {
            "id": r.token_id,
            "role": r.role,
            "enabled": r.enabled,
            "created_at": r.created_at,
        }
        for r in recs
    ], indent=2))
elif args.cmd == "create":
    try:
        rec, secret = store.create_token(args.id, args.role)
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        sys.exit(2)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(secret + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
        print(json.dumps({"ok": True, "id": rec.token_id, "role": rec.role, "out": str(p)}))
    else:
        print(json.dumps({"ok": True, "id": rec.token_id, "role": rec.role, "token": secret}))
elif args.cmd == "revoke":
    ok = store.revoke_token(args.id)
    if not ok:
        sys.stderr.write(f"Token '{args.id}' not found.\n")
        sys.exit(1)
    print(json.dumps({"ok": True, "id": args.id, "enabled": False}))
PYTOK
