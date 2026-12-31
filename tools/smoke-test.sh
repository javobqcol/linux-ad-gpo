#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Quick live smoke test for linux-ad-gpo lab/production servers (DC1, optional DC2, optional FS1).
#
# Usage:
#   ./tools/smoke-test.sh --dc1 10.10.0.10 [--dc2 10.10.0.11] [--fs 10.10.0.12]

set -euo pipefail

DC1=""
DC2=""
FS1=""
FAILS=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dc1) DC1="$2"; shift 2 ;;
        --dc2) DC2="$2"; shift 2 ;;
        --fs) FS1="$2"; shift 2 ;;
        -h|--help)
            echo "Usage: $0 --dc1 <IP> [--dc2 <IP>] [--fs <IP>]"
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

[ -n "$DC1" ] || { echo "ERROR: --dc1 <IP> is required." >&2; exit 1; }

check_tcp() {
    local label="$1" host="$2" port="$3"
    if timeout 2 bash -c "echo >/dev/tcp/${host}/${port}" 2>/dev/null; then
        printf '  \033[32mPASS\033[0m  %-28s %s:%s\n' "$label" "$host" "$port"
    else
        printf '  \033[31mFAIL\033[0m  %-28s %s:%s\n' "$label" "$host" "$port"
        FAILS=$((FAILS + 1))
    fi
}

echo "=== linux-ad-gpo Smoke Test ==="
echo "Primary DC (${DC1}):"
check_tcp "AD LDAP" "$DC1" 389
check_tcp "DNS" "$DC1" 53
check_tcp "Kerberos" "$DC1" 88
check_tcp "Cockpit Web UI" "$DC1" 9090
check_tcp "Core GPO API" "$DC1" 8760

if [ -n "$DC2" ]; then
    echo "Replica DC (${DC2}):"
    check_tcp "AD LDAP" "$DC2" 389
    check_tcp "DNS" "$DC2" 53
    check_tcp "Kerberos" "$DC2" 88
    check_tcp "Cockpit Standby" "$DC2" 9090
fi

if [ -n "$FS1" ]; then
    echo "File Server (${FS1}):"
    check_tcp "SMB" "$FS1" 445
    check_tcp "SSH" "$FS1" 22
fi

echo "==============================="
if [ "$FAILS" -gt 0 ]; then
    printf '\033[31mFAILED: %d check(s) failed.\033[0m\n' "$FAILS"
    exit 1
fi
printf '\033[32mALL CHECKS PASSED.\033[0m\n'
