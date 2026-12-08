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
import json
import os
import sys
from pathlib import Path

from server.api.tokens import TokenStore, VALID_ROLES

tokens_dir = Path(sys.argv[1])
args = sys.argv[2:]
if not args:
    sys.stderr.write("Usage: linux-ad-gpo-token {create|list|revoke} ...\n")
    sys.exit(2)

cmd = args[0].lower()
store = TokenStore(tokens_dir)

if cmd == "list":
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
elif cmd == "create":
    if len(args) < 3:
        sys.stderr.write("Usage: linux-ad-gpo-token create <id> <agent|extension:read|admin> [--out <path>]\n")
        sys.exit(2)
    tid, role = args[1], args[2]
    out_file = ""
    if len(args) >= 5 and args[3] == "--out":
        out_file = args[4]
    if role not in VALID_ROLES:
        sys.stderr.write(f"Invalid role '{role}'. Expected one of: {', '.join(sorted(VALID_ROLES))}\n")
        sys.exit(2)
    rec, secret = store.create_token(tid, role)
    if out_file:
        p = Path(out_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(secret + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
        print(json.dumps({"ok": True, "id": rec.token_id, "role": rec.role, "out": str(p)}))
    else:
        print(json.dumps({"ok": True, "id": rec.token_id, "role": rec.role, "token": secret}))
elif cmd == "revoke":
    if len(args) < 2:
        sys.stderr.write("Usage: linux-ad-gpo-token revoke <id>\n")
        sys.exit(2)
    ok = store.revoke_token(args[1])
    if not ok:
        sys.stderr.write(f"Token '{args[1]}' not found.\n")
        sys.exit(1)
    print(json.dumps({"ok": True, "id": args[1], "enabled": False}))
else:
    sys.stderr.write(f"Unknown command: {cmd}\n")
    sys.exit(2)
PYTOK
