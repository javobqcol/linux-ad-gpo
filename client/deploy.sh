#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# linux-ad-gpo — Neutral Multi-Distro Workstation Deployment Orchestrator
# Supports non-interactive CLI (--host/--tasks) and interactive menu (gum or basic prompt).

set -euo pipefail

CLIENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export CLIENT_DIR

# Defaults (overridden by /etc/linux-ad-gpo/server.conf and client/client.conf)
ORG_NAME="Example Organization"
DOMAIN="ad.example.internal"
REALM="AD.EXAMPLE.INTERNAL"
WORKGROUP="AD"
DC_HOSTNAME="dc01"
DC_SERVERS=""
SERVER_IP="10.10.0.10"
GPO_API_PORT="8760"
GPO_API_TLS="1"
AD_JOIN_OU="Workstations"
HOST_PREFIX="WKST-"
TOTAL_HOSTS=20
SSH_USER="admin"
DC_SSH_USER="admin"
OVERRIDE_REGIONAL="${OVERRIDE_REGIONAL:-0}"
TIMEZONE=""
LOCALE=""
KEYMAP_CONSOLE=""
KEYMAP_X11=""
PACMAN_CACHE_URL=""

if [ -r /etc/linux-ad-gpo/server.conf ]; then
    # shellcheck source=/dev/null
    source /etc/linux-ad-gpo/server.conf
fi
if [ -r "${CLIENT_DIR}/client.conf" ]; then
    # shellcheck source=/dev/null
    source "${CLIENT_DIR}/client.conf"
fi
[ -z "${DC_SERVERS:-}" ] && DC_SERVERS="${DC_HOSTNAME}.${DOMAIN}"

# shellcheck source=/dev/null
source "${CLIENT_DIR}/lib/pkg-compat.sh"
# shellcheck source=/dev/null
source "${CLIENT_DIR}/lib/ssh-runner.sh"
# shellcheck source=/dev/null
source "${CLIENT_DIR}/lib/00-ad-join.sh"
# shellcheck source=/dev/null
source "${CLIENT_DIR}/lib/01-base-sddm.sh"
# shellcheck source=/dev/null
source "${CLIENT_DIR}/lib/02-gpo-agent.sh"

usage() {
    cat << 'EOF_USAGE'
Usage: deploy.sh [options]

Multi-distro workstation deployment orchestrator for linux-ad-gpo
(Arch Linux, Fedora KDE/GNOME, Debian/Kubuntu, openSUSE Tumbleweed).

Options:
  --host <target>         Target workstation hostname, FQDN, or IP (repeatable or comma-separated)
  --tasks <list>          Comma-separated tasks (default: interactive menu):
                            ad-join   Join Samba 4 AD (Kerberos + SSSD + PAM/NSS)
                            base      Desktop baseline (ZRAM, WoL, earlyoom, SDDM theme or GDM)
                            agent     Install/update Python GPO agent & Contract v1 *.d/ hooks
                            upgrade   Run distro package updates + Flatpak updates
                            ssh-key   Provision key-only 'linux-ad-gpo-deploy' service account
                            reboot    Reboot target workstation
                            poweroff  Power off target workstation
  --ssh-user <user>       Local admin or 'linux-ad-gpo-deploy' user (default from client.conf)
  --ssh-pass <pass>       Optional SSH/sudo password (otherwise prompted securely)
  --ad-user <user>        AD domain join user (default: Administrator)
  --ad-pass <pass>        AD domain join password (otherwise prompted securely)
  --ad-ou <ou>            Target AD OU relative to Base DN (default from client.conf)
  --fetch-creds           Download agent.token & ca.pem from DC into client/
  --list-tasks            Print available tasks and exit
  -h, --help              Show this help and exit

Environment variables:
  GPO_NON_INTERACTIVE=1   Fail instead of prompting for missing passwords
  SSH_KEY_FILE=<path>     Private SSH key for key-based auth (default: ~/.ssh/linux_ad_gpo_ed25519)
  OVERRIDE_REGIONAL=1     Also apply DC locale/timezone/keymap to workstations (default: 0)

Examples:
  ./client/deploy.sh --fetch-creds
  ./client/deploy.sh --host 10.0.10.50 --ssh-user admin --tasks ad-join,base,agent,ssh-key
  GPO_NON_INTERACTIVE=1 ./client/deploy.sh --host 10.0.10.50,10.0.10.51 --ssh-user linux-ad-gpo-deploy --tasks agent

Run without --host for interactive mode. See also: man linux-ad-gpo(8)
EOF_USAGE
}

fetch_credentials_from_dc() {
    echo "▶ Fetching agent.token and ca.pem from ${DC_SSH_USER}@${SERVER_IP}..."
    local tmp_tok tmp_ca
    tmp_tok=$(mktemp /tmp/gpo_tok_XXXXXX)
    tmp_ca=$(mktemp /tmp/gpo_ca_XXXXXX)
    trap 'rm -f "$tmp_tok" "$tmp_ca"' RETURN

    if ssh -o ConnectTimeout=6 -o StrictHostKeyChecking=accept-new "${DC_SSH_USER}@${SERVER_IP}" \
        'sudo cat /etc/linux-ad-gpo/agent.token' > "$tmp_tok" && [ -s "$tmp_tok" ]; then
        install -m 0600 "$tmp_tok" "${CLIENT_DIR}/agent.token"
        echo "✔ Saved ${CLIENT_DIR}/agent.token (mode 0600)"
    else
        echo "✘ Failed to fetch /etc/linux-ad-gpo/agent.token from ${SERVER_IP}." >&2
        return 1
    fi

    if ssh -o ConnectTimeout=6 -o StrictHostKeyChecking=accept-new "${DC_SSH_USER}@${SERVER_IP}" \
        'sudo cat /etc/linux-ad-gpo/pki/ca.pem' > "$tmp_ca" && [ -s "$tmp_ca" ]; then
        install -m 0644 "$tmp_ca" "${CLIENT_DIR}/ca.pem"
        echo "✔ Saved ${CLIENT_DIR}/ca.pem (mode 0644)"
    else
        echo "⚠ Could not fetch /etc/linux-ad-gpo/pki/ca.pem (continue only if TLS is disabled)." >&2
    fi
}

resolve_target_host() {
    local target="$1"
    if [[ "$target" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        printf '%s\n' "$target"
        return 0
    fi
    if getent ahostsv4 "${target}.${DOMAIN}" >/dev/null 2>&1; then
        printf '%s.%s\n' "$target" "$DOMAIN"
        return 0
    fi
    if getent ahostsv4 "$target" >/dev/null 2>&1; then
        printf '%s\n' "$target"
        return 0
    fi
    if command -v dig >/dev/null 2>&1; then
        local ip
        ip=$(dig +short +time=2 +tries=1 "@${SERVER_IP}" "${target}.${DOMAIN}" A 2>/dev/null | head -n1 || true)
        if [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
            printf '%s\n' "$ip"
            return 0
        fi
    fi
    if getent ahostsv4 "${target}.local" >/dev/null 2>&1; then
        printf '%s.local\n' "$target"
        return 0
    fi
    printf '%s\n' "$target"
}

build_task_script() {
    local out_script="$1"
    shift
    local -a tasks=("$@")
    local need_pkg=0
    local t
    for t in "${tasks[@]}"; do
        case "$t" in
            ad-join|base|agent|upgrade) need_pkg=1 ;;
        esac
    done

    {
        echo '#!/usr/bin/env bash'
        echo 'set -euo pipefail'
        if [ "$need_pkg" = "1" ]; then
            payload_pkg_helpers
        fi
        for t in "${tasks[@]}"; do
            case "$t" in
                ad-join) payload_ad_join ;;
                base)    payload_base_sddm ;;
                agent)   payload_gpo_agent ;;
                upgrade) echo 'gpo_pkg_upgrade' ;;
                reboot)  echo 'echo "Rebooting workstation..."; if command -v systemd-run >/dev/null 2>&1; then systemd-run --no-block --on-active=2s systemctl reboot >/dev/null 2>&1; else nohup bash -c "sleep 2; systemctl reboot" >/dev/null 2>&1 & fi' ;;
                poweroff) echo 'echo "Powering off workstation..."; if command -v systemd-run >/dev/null 2>&1; then systemd-run --no-block --on-active=2s systemctl poweroff >/dev/null 2>&1; else nohup bash -c "sleep 2; systemctl poweroff" >/dev/null 2>&1 & fi' ;;
                *)
                    echo "Unknown task: $t" >&2
                    exit 1
                    ;;
            esac
        done
    } > "$out_script"
    chmod 0700 "$out_script"
}

run_tasks_on_hosts() {
    local -a hosts=()
    local -a tasks=()
    local h t
    IFS=',' read -r -a hosts <<< "$1"
    IFS=',' read -r -a tasks <<< "$2"

    local need_agent=0 need_ad=0 only_ssh_key=1
    for t in "${tasks[@]}"; do
        [ "$t" = "agent" ] && need_agent=1
        [ "$t" = "ad-join" ] && need_ad=1
        [ "$t" != "ssh-key" ] && only_ssh_key=0
    done

    if [ "$need_agent" = "1" ] && [ ! -r "${CLIENT_DIR}/agent.token" ] && [ ! -r /etc/linux-ad-gpo/agent.token ]; then
        echo "⚠ ${CLIENT_DIR}/agent.token not found. Run './deploy.sh --fetch-creds' first or copy it from the DC." >&2
    fi

    if [ -z "${SUDO_PASS:-}" ] && [ "${GPO_NON_INTERACTIVE:-0}" != "1" ]; then
        read -r -s -p "SSH / sudo password for ${SSH_USER}: " SUDO_PASS
        echo ""
    fi

    if [ "$need_ad" = "1" ] && [ -z "${AD_JOIN_PASS:-}" ]; then
        if [ "${GPO_NON_INTERACTIVE:-0}" = "1" ]; then
            echo "✘ AD join password is required for task 'ad-join'." >&2
            return 1
        fi
        read -r -s -p "Active Directory password for ${AD_JOIN_USER}@${REALM}: " AD_JOIN_PASS
        echo ""
    fi
    export AD_JOIN_USER AD_JOIN_PASS AD_JOIN_OU

    local task_script=""
    if [ "$only_ssh_key" = "0" ]; then
        local -a remote_tasks=()
        for t in "${tasks[@]}"; do
            [ "$t" = "ssh-key" ] || remote_tasks+=("$t")
        done
        task_script=$(mktemp /tmp/linux_ad_gpo_deploy_XXXXXX.sh)
        trap 'rm -f "$task_script"' RETURN
        build_task_script "$task_script" "${remote_tasks[@]}"
    fi

    local failed=0
    for h in "${hosts[@]}"; do
        h=$(printf '%s' "$h" | tr -d '[:space:]')
        [ -n "$h" ] || continue
        local resolved
        resolved=$(resolve_target_host "$h")
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo "Target: ${h} (resolved: ${resolved})"
        local has_key_task=0
        for t in "${tasks[@]}"; do [ "$t" = "ssh-key" ] && has_key_task=1; done
        if [ "$has_key_task" = "1" ]; then
            if ! install_ssh_key_on_host "$resolved" "$SUDO_PASS"; then
                failed=$((failed + 1))
                continue
            fi
        fi
        if [ -n "$task_script" ]; then
            if ! run_on_host "$resolved" "$task_script" "$SUDO_PASS" "$need_agent" "$h"; then
                echo "✘ [${h}] Deployment failed." >&2
                failed=$((failed + 1))
            else
                echo "✔ [${h}] Deployment completed."
            fi
        fi
    done

    return "$failed"
}

interactive_menu() {
    echo "══ linux-ad-gpo — Workstation Deployment Orchestrator (${DOMAIN}) ══"
    local action=""
    if command -v gum >/dev/null 2>&1; then
        action=$(gum choose \
            "Deploy Full Stack (ad-join + base + agent)" \
            "Deploy Custom Tasks" \
            "Fetch Credentials from DC (agent.token + ca.pem)" \
            "Install SSH Key on Host" \
            "Exit")
    else
        echo "1) Deploy Full Stack (ad-join + base + agent)"
        echo "2) Deploy Custom Tasks"
        echo "3) Fetch Credentials from DC (agent.token + ca.pem)"
        echo "4) Install SSH Key on Host"
        echo "5) Exit"
        read -r -p "Select option [1-5]: " opt
        case "$opt" in
            1) action="Deploy Full Stack (ad-join + base + agent)" ;;
            2) action="Deploy Custom Tasks" ;;
            3) action="Fetch Credentials from DC (agent.token + ca.pem)" ;;
            4) action="Install SSH Key on Host" ;;
            *) action="Exit" ;;
        esac
    fi

    case "$action" in
        "Fetch Credentials from DC"*)
            fetch_credentials_from_dc
            ;;
        "Deploy Full Stack"*)
            read -r -p "Target host(s) (comma-separated, e.g. ${HOST_PREFIX}01 or IP): " hosts_in
            [ -n "$hosts_in" ] && run_tasks_on_hosts "$hosts_in" "ad-join,base,agent"
            ;;
        "Deploy Custom Tasks")
            read -r -p "Target host(s) (comma-separated): " hosts_in
            read -r -p "Tasks (ad-join,base,agent,upgrade,ssh-key,reboot,poweroff): " tasks_in
            [ -n "$hosts_in" ] && [ -n "$tasks_in" ] && run_tasks_on_hosts "$hosts_in" "$tasks_in"
            ;;
        "Install SSH Key"*)
            read -r -p "Target host(s) (comma-separated): " hosts_in
            [ -n "$hosts_in" ] && run_tasks_on_hosts "$hosts_in" "ssh-key"
            ;;
        *)
            exit 0
            ;;
    esac
}

HOSTS_ARG=""
TASKS_ARG=""
SUDO_PASS="${SUDO_PASS:-}"
AD_JOIN_USER="${AD_JOIN_USER:-Administrator}"
AD_JOIN_PASS="${AD_JOIN_PASS:-}"
DO_FETCH_CREDS=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --host)       HOSTS_ARG="${HOSTS_ARG:+${HOSTS_ARG},}$2"; shift 2 ;;
        --tasks)      TASKS_ARG="$2"; shift 2 ;;
        --ssh-user)   SSH_USER="$2"; shift 2 ;;
        --ssh-pass)   SUDO_PASS="$2"; shift 2 ;;
        --ad-user)    AD_JOIN_USER="$2"; shift 2 ;;
        --ad-pass)    AD_JOIN_PASS="$2"; shift 2 ;;
        --ad-ou)      AD_JOIN_OU="$2"; shift 2 ;;
        --fetch-creds) DO_FETCH_CREDS=1; shift ;;
        --list-tasks)
            printf '%s\n' ad-join base agent upgrade ssh-key reboot poweroff
            exit 0
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

if [ "$DO_FETCH_CREDS" = "1" ]; then
    fetch_credentials_from_dc
    exit 0
fi

if [ -z "$HOSTS_ARG" ]; then
    interactive_menu
    exit 0
fi

if [ -z "$TASKS_ARG" ]; then
    TASKS_ARG="ad-join,base,agent"
fi

run_tasks_on_hosts "$HOSTS_ARG" "$TASKS_ARG"
