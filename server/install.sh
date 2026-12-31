#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# linux-ad-gpo — Modular Enterprise Server Installer (Debian 13 / Trixie)
# Usage:
#   sudo ./server/install.sh [--lang en|es] [--non-interactive]
set -euo pipefail

SERVER_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SERVER_DIR}/.." && pwd)"
LIB_DIR="${SERVER_DIR}/lib"
MODULES_DIR="${SERVER_DIR}/modules"
export SERVER_DIR REPO_ROOT LIB_DIR MODULES_DIR

usage() {
    cat << 'EOF_USAGE'
Usage: sudo ./server/install.sh [options]

Modular Debian 13 (Trixie) enterprise server installer for linux-ad-gpo.
Provisions Samba 4 Active Directory DC, HTTPS Core API (:8760), Domain CA,
Cockpit plugins (ad-directory, plasma-gpo), and staged optional addons.

Options:
  --lang <en|es>          Installer UI language (default: auto-detected from $LANG)
  --non-interactive, -y   Run without interactive prompts (uses env vars or defaults)
  -h, --help              Show this help and exit

Key environment overrides (for --non-interactive):
  ORG_NAME, DOMAIN, REALM, WORKGROUP, DC_HOSTNAME, SERVER_CIDR, GATEWAY,
  NET_IFACE, DNS_FORWARDER, AD_ADMIN_PASS, GPO_API_PORT, GPO_API_TLS,
  USE_SAMBA_BACKPORTS (default: 1 on Debian 13 to pull supported Samba 4.25.x)

Examples:
  sudo ./server/install.sh
  sudo ./server/install.sh --lang es
  sudo DOMAIN=ad.corp.internal REALM=AD.CORP.INTERNAL ./server/install.sh -y

See also: man linux-ad-gpo(8)
EOF_USAGE
}

REQ_LANG=""
NON_INTERACTIVE="${NON_INTERACTIVE:-0}"
while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --lang) REQ_LANG="${2:-en}"; shift 2 ;;
        --lang=*) REQ_LANG="${1#*=}"; shift ;;
        --non-interactive|-y) NON_INTERACTIVE=1; shift ;;
        *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
    esac
done
export NON_INTERACTIVE

# shellcheck source=/dev/null
source "${LIB_DIR}/i18n.sh"
i18n_init "$REQ_LANG"
# shellcheck source=/dev/null
source "${LIB_DIR}/ui.sh"

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
    ui_err "$(t err_root)"
    exit 1
fi

ui_log_init

_sanitize_regional() {
    local val="${1:-}" fallback="$2"
    val=$(printf '%s' "$val" | xargs 2>/dev/null || printf '%s' "$val")
    case "$val" in
        ""|"(unset)"|"n/a"|"N/A"|"none"|"None") printf '%s' "$fallback" ;;
        *) printf '%s' "$val" ;;
    esac
}

# --- Regional & network auto-detection ---
detect_regional_defaults() {
    local det_loc det_tz det_km_c det_km_x
    det_loc=$(localectl status 2>/dev/null | awk -F= '/LANG=/{print $2; exit}' || true)
    det_loc=$(_sanitize_regional "$det_loc" "${LANG:-en_US.UTF-8}")
    det_loc=$(_sanitize_regional "$det_loc" "en_US.UTF-8")
    det_tz=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo "UTC")
    det_tz=$(_sanitize_regional "$det_tz" "UTC")
    det_km_c=$(localectl status 2>/dev/null | awk -F': ' '/VC Keymap/{print $2; exit}' || true)
    det_km_c=$(_sanitize_regional "$det_km_c" "us")
    det_km_x=$(localectl status 2>/dev/null | awk -F': ' '/X11 Layout/{print $2; exit}' || true)
    det_km_x=$(_sanitize_regional "$det_km_x" "us")

    LOCALE=$(_sanitize_regional "${LOCALE:-$det_loc}" "$det_loc")
    TIMEZONE=$(_sanitize_regional "${TIMEZONE:-$det_tz}" "$det_tz")
    KEYMAP_CONSOLE=$(_sanitize_regional "${KEYMAP_CONSOLE:-$det_km_c}" "$det_km_c")
    KEYMAP_X11=$(_sanitize_regional "${KEYMAP_X11:-$det_km_x}" "$det_km_x")
}

detect_network_defaults() {
    local def_iface def_cidr def_gw
    def_iface=$(ip -o -4 route show to default 2>/dev/null | awk '{print $5; exit}' || true)
    [ -z "$def_iface" ] && def_iface=$(ip -o link show 2>/dev/null | awk -F': ' '$2 != "lo" {print $2; exit}' | cut -d'@' -f1 || true)
    [ -z "$def_iface" ] && def_iface="eth0"
    def_cidr=$(ip -o -4 addr show dev "$def_iface" 2>/dev/null | awk '{print $4; exit}' || true)
    [ -z "$def_cidr" ] && def_cidr="10.10.0.10/24"
    def_gw=$(ip -o -4 route show to default 2>/dev/null | awk '{print $3; exit}' || true)

    NET_IFACE="${NET_IFACE:-$def_iface}"
    SERVER_CIDR="${SERVER_CIDR:-$def_cidr}"
    GATEWAY="${GATEWAY:-$def_gw}"
}

compute_network_vars() {
    local cidr="$1" gw_in="${2:-}" py_out
    if ! py_out=$(python3 - "$cidr" "$gw_in" << 'PYNET'
import ipaddress, shlex, sys
cidr = sys.argv[1].strip()
gw_in = sys.argv[2].strip()
if "/" not in cidr:
    sys.stderr.write("CIDR prefix required (e.g. 10.10.0.10/24)\n")
    sys.exit(1)
iface = ipaddress.IPv4Interface(cidr)
net = iface.network
hosts = list(net.hosts())
gw = gw_in if gw_in else str(hosts[0])
octs = str(net.network_address).split(".")
if net.prefixlen >= 24:
    rev_zone = f"{octs[2]}.{octs[1]}.{octs[0]}.in-addr.arpa"
elif net.prefixlen >= 16:
    rev_zone = f"{octs[1]}.{octs[0]}.in-addr.arpa"
else:
    rev_zone = f"{octs[0]}.in-addr.arpa"
for k, v in {
    "DC_IP": str(iface.ip),
    "NET_PREFIX": str(net.prefixlen),
    "SUBNET_ADDR": str(net.network_address),
    "NETMASK": str(net.netmask),
    "SUGGESTED_GW": gw,
    "REV_ZONE": rev_zone,
}.items():
    print(f"{k}={shlex.quote(v)}")
PYNET
    ); then
        return 1
    fi
    eval "$py_out"
}

# Defaults (overrideable via environment variables for --non-interactive)
ORG_NAME="${ORG_NAME:-Example Organization}"
DC_HOSTNAME="${DC_HOSTNAME:-dc01}"
DOMAIN="${DOMAIN:-ad.example.internal}"
WORKGROUP="${WORKGROUP:-}"
AD_ADMIN_PASS="${AD_ADMIN_PASS:-${ADMIN_PASS:-}}"
AD_PASS_AUTO="0"
AD_PWD_PROFILE="${AD_PWD_PROFILE:-strict}"
DNS_FORWARDER="${DNS_FORWARDER:-1.1.1.1}"
CONFIGURE_STATIC_IP="${CONFIGURE_STATIC_IP:-0}"
USE_SAMBA_BACKPORTS="${USE_SAMBA_BACKPORTS:-1}"
GPO_API_PORT="${GPO_API_PORT:-8760}"
GPO_API_TLS="${GPO_API_TLS:-1}"
LOAD_DEMO_DATA="${LOAD_DEMO_DATA:-0}"
ENABLE_GPO_WIZARD="${ENABLE_GPO_WIZARD:-0}"
ENABLE_CLIENT_DEPLOY="${ENABLE_CLIENT_DEPLOY:-0}"
ENABLE_SERVER_OPS="${ENABLE_SERVER_OPS:-0}"

preflight_checks() {
    ui_banner
    ui_section "Step 0/4" "$(t sec_preflight)" "$(t sec_preflight_sub)"

    if [ -r /etc/os-release ]; then
        # shellcheck source=/dev/null
        source /etc/os-release
        ui_info "OS: ${C_WHITE}${PRETTY_NAME:-Linux}${C_RESET}"
    fi

    local missing_pre=()
    command -v python3 >/dev/null 2>&1 || missing_pre+=(python3)
    command -v ip >/dev/null 2>&1 || missing_pre+=(iproute2)
    command -v curl >/dev/null 2>&1 || missing_pre+=(curl)
    if [ "${#missing_pre[@]}" -gt 0 ]; then
        ui_run "Updating APT lists" apt-get update
        ui_run "Installing preflight tools (${missing_pre[*]})" env DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing_pre[@]}" ca-certificates
    fi

    detect_regional_defaults
    detect_network_defaults
    ui_ok "Regional defaults: LOCALE=${LOCALE}, TZ=${TIMEZONE}, KEYMAP=${KEYMAP_X11}"
    ui_hint "Log file: ${INSTALL_LOG}"
}

step_1_identity() {
    ui_section "Step 1/4" "$(t sec_identity)" "$(t sec_identity_sub)"
    ui_ask ORG_NAME "$(t ask_org)" "$ORG_NAME"

    while true; do
        ui_ask DC_HOSTNAME "$(t ask_dc_host)" "$DC_HOSTNAME"
        DC_HOSTNAME="${DC_HOSTNAME%%.*}"
        DC_HOSTNAME="${DC_HOSTNAME,,}"
        [[ "$DC_HOSTNAME" =~ ^[a-z][a-z0-9-]{0,14}$ ]] && break
        ui_err "Invalid hostname (1-15 chars: a-z, 0-9, -)."
    done

    while true; do
        ui_ask DOMAIN "$(t ask_domain)" "$DOMAIN" "$(t ask_domain_help)"
        DOMAIN="${DOMAIN,,}"
        if [[ "$DOMAIN" == *.local || "$DOMAIN" == "local" ]]; then
            ui_err "$(t err_dot_local)"
            continue
        fi
        [[ "$DOMAIN" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] && break
        ui_err "Invalid DNS domain (e.g. ad.example.internal)."
    done
    REALM="${DOMAIN^^}"

    local auto_wg
    auto_wg=$(printf '%s' "${DOMAIN%%.*}" | tr '[:lower:]' '[:upper:]' | cut -c1-15)
    [ -z "$WORKGROUP" ] && WORKGROUP="$auto_wg"
    while true; do
        ui_ask WORKGROUP "$(t ask_workgroup)" "$WORKGROUP"
        WORKGROUP="${WORKGROUP^^}"
        [[ "$WORKGROUP" =~ ^[A-Z0-9_-]{1,15}$ ]] && break
        ui_err "Invalid NetBIOS workgroup."
    done

    if [ ! -f /var/lib/samba/private/sam.ldb ]; then
        if [ -n "$AD_ADMIN_PASS" ]; then
            ui_ok "Using Administrator password provided via environment."
        elif [ "$NON_INTERACTIVE" = "1" ]; then
            AD_ADMIN_PASS="$(ui_gen_password 16)"
            AD_PASS_AUTO="1"
            ui_ok "Auto-generated Administrator password."
        else
            local pwd_choice=""
            ui_ask pwd_choice "Administrator@${REALM} password (1=Enter manually, 2=Auto-generate)" "2"
            if [ "$pwd_choice" = "1" ]; then
                while true; do
                    local p1="" p2=""
                    printf '  %s?%s Password for Administrator@%s: ' "${C_MAGENTA}" "${C_RESET}" "$REALM"
                    IFS= read -rs p1; echo ""
                    if ! ui_validate_ad_password "$p1"; then
                        ui_err "Password must be >= 8 chars with at least 3 of: upper, lower, digit, symbol."
                        continue
                    fi
                    printf '  %s?%s Confirm password: ' "${C_MAGENTA}" "${C_RESET}"
                    IFS= read -rs p2; echo ""
                    [ "$p1" = "$p2" ] || { ui_err "Passwords do not match."; continue; }
                    AD_ADMIN_PASS="$p1"
                    break
                done
            else
                AD_ADMIN_PASS="$(ui_gen_password 16)"
                AD_PASS_AUTO="1"
                ui_ok "Auto-generated strong Administrator password (shown at the end)."
            fi
        fi
    else
        ui_info "Existing Samba AD domain detected; preserving Administrator account."
    fi

    local pdef="1"
    [ "$AD_PWD_PROFILE" = "relaxed" ] && pdef="2"
    local popt=""
    ui_ask popt "$(t ask_pwd_mode)" "$pdef"
    if [ "$popt" = "2" ]; then
        AD_PWD_PROFILE="relaxed"
    else
        AD_PWD_PROFILE="strict"
    fi
}

step_2_network() {
    ui_section "Step 2/4" "$(t sec_network)" "$(t sec_network_sub)"

    mapfile -t IFACES < <(ip -o link show | awk -F': ' '$2 != "lo" {print $2}' | cut -d'@' -f1)
    if [ "${#IFACES[@]}" -gt 0 ]; then
        local idx=1 def_idx=1 dev ip_cur
        for dev in "${IFACES[@]}"; do
            ip_cur=$(ip -o -4 addr show dev "$dev" 2>/dev/null | awk '{print $4; exit}' || true)
            printf '    %s[%d]%s %-14s %s\n' "${C_CYAN}" "$idx" "${C_RESET}" "$dev" "${ip_cur:-no IPv4}"
            [ "$dev" = "$NET_IFACE" ] && def_idx="$idx"
            idx=$((idx + 1))
        done
        local sel=""
        ui_ask sel "$(t ask_iface)" "$def_idx"
        if [[ "$sel" =~ ^[0-9]+$ ]] && [ "$sel" -ge 1 ] && [ "$sel" -le "${#IFACES[@]}" ]; then
            NET_IFACE="${IFACES[$((sel - 1))]}"
            local det_cidr
            det_cidr=$(ip -o -4 addr show dev "$NET_IFACE" 2>/dev/null | awk '{print $4; exit}' || true)
            [ -n "$det_cidr" ] && SERVER_CIDR="$det_cidr"
        fi
    fi

    while true; do
        ui_ask SERVER_CIDR "$(t ask_cidr)" "$SERVER_CIDR"
        compute_network_vars "$SERVER_CIDR" "$GATEWAY" && break
        ui_err "Invalid IP/CIDR."
    done

    ui_ask GATEWAY "$(t ask_gw)" "${GATEWAY:-$SUGGESTED_GW}"
    ui_ask DNS_FORWARDER "$(t ask_dns_fwd)" "$DNS_FORWARDER"
    ui_ok "Subnet: ${SUBNET_ADDR}/${NET_PREFIX} · Reverse zone: ${REV_ZONE}"
}

step_3_api_and_demo() {
    ui_section "Step 3/4" "$(t sec_api)" "$(t sec_api_sub)"
    ui_ask GPO_API_PORT "$(t ask_api_port)" "$GPO_API_PORT"

    local tls_def="Y"
    [ "$GPO_API_TLS" = "0" ] && tls_def="N"
    if ui_confirm "$(t ask_enable_tls)" "$tls_def"; then
        GPO_API_TLS="1"
    else
        GPO_API_TLS="0"
    fi

    local demo_def="N"
    [ "$LOAD_DEMO_DATA" = "1" ] && demo_def="Y"
    if ui_confirm "$(t ask_demo)" "$demo_def"; then
        LOAD_DEMO_DATA="1"
    else
        LOAD_DEMO_DATA="0"
    fi

    local wiz_def="N"
    [ "$ENABLE_GPO_WIZARD" = "1" ] && wiz_def="Y"
    if ui_confirm "$(t ask_addon_wizard)" "$wiz_def"; then
        ENABLE_GPO_WIZARD="1"
    else
        ENABLE_GPO_WIZARD="0"
    fi

    local dep_def="N"
    [ "$ENABLE_CLIENT_DEPLOY" = "1" ] && dep_def="Y"
    if ui_confirm "$(t ask_addon_deploy)" "$dep_def"; then
        ENABLE_CLIENT_DEPLOY="1"
    else
        ENABLE_CLIENT_DEPLOY="0"
    fi

    local ops_def="N"
    [ "$ENABLE_SERVER_OPS" = "1" ] && ops_def="Y"
    if ui_confirm "$(t ask_addon_server_ops)" "$ops_def"; then
        ENABLE_SERVER_OPS="1"
    else
        ENABLE_SERVER_OPS="0"
    fi
}

step_4_review() {
    ui_section "Step 4/4" "$(t sec_review)" "$(t sec_review_sub)"
    printf '  %s╭────────────────────────────────────────────────────────────────────%s\n' "${C_CYAN}" "${C_RESET}"
    ui_box_line "Organization" "$ORG_NAME"
    ui_box_line "DC FQDN" "${DC_HOSTNAME}.${DOMAIN}"
    ui_box_line "AD Realm / Workgroup" "${REALM} / ${WORKGROUP}"
    ui_box_line "Password Policy" "$AD_PWD_PROFILE"
    ui_box_line "Interface / IP" "${NET_IFACE} -> ${DC_IP}/${NET_PREFIX} (GW: ${GATEWAY})"
    ui_box_line "Reverse DNS Zone" "$REV_ZONE"
    ui_box_line "Core GPO API" "$([ "$GPO_API_TLS" = "1" ] && echo "https" || echo "http")://${DC_IP}:${GPO_API_PORT}"
    ui_box_line "Regional Defaults" "${LOCALE} · ${TIMEZONE} · ${KEYMAP_X11}"
    ui_box_line "Demo Data" "$([ "$LOAD_DEMO_DATA" = "1" ] && echo "Yes (removable with --clean)" || echo "No")"
    local addons_summary="None (Core only: ad-directory, plasma-gpo)"
    local _alist=()
    [ "$ENABLE_GPO_WIZARD" = "1" ] && _alist+=("gpo-wizard")
    [ "$ENABLE_CLIENT_DEPLOY" = "1" ] && _alist+=("client-deploy")
    [ "$ENABLE_SERVER_OPS" = "1" ] && _alist+=("server-ops")
    [ "${#_alist[@]}" -gt 0 ] && addons_summary="${_alist[*]}"
    ui_box_line "Cockpit Addons" "$addons_summary"
    printf '  %s╰────────────────────────────────────────────────────────────────────%s\n' "${C_CYAN}" "${C_RESET}"
    echo ""
    if ! ui_confirm "$(t ask_proceed)" "Y"; then
        ui_warn "Installation cancelled."
        exit 0
    fi
}

final_health_check() {
    ui_section "$(t done_title)" "$(t sec_verify)" "$(t sec_verify_sub)"
    local svc
    for svc in samba-ad-dc chrony avahi-daemon linux-ad-gpo-api cockpit.socket; do
        if systemctl is-active --quiet "$svc" 2>/dev/null; then
            ui_ok "Service active: ${svc}"
        else
            ui_err "Service INACTIVE: ${svc} (check: journalctl -u ${svc} -n 30)"
        fi
    done

    local proto="http" curl_args=(-fsS --max-time 4)
    if [ "$GPO_API_TLS" = "1" ]; then
        proto="https"
        curl_args+=(--cacert /etc/linux-ad-gpo/pki/ca.pem)
    fi
    if curl "${curl_args[@]}" "${proto}://127.0.0.1:${GPO_API_PORT}/api/v1/health" >/dev/null 2>&1; then
        ui_ok "Core API health endpoint verified (${proto}://${DC_IP}:${GPO_API_PORT}/api/v1/health)"
    else
        ui_warn "Core API health check failed (check: journalctl -u linux-ad-gpo-api -n 30)"
    fi

    echo ""
    printf '  %s╭────────────────────────────────────────────────────────────────────%s\n' "${C_GREEN}" "${C_RESET}"
    ui_box_line "Cockpit Web UI" "https://${DC_IP}:9090"
    ui_box_line "Core GPO API" "${proto}://${DC_IP}:${GPO_API_PORT}/api/v1/health"
    ui_box_line "Domain CA Cert" "/etc/linux-ad-gpo/pki/ca.pem"
    ui_box_line "Agent Token" "/etc/linux-ad-gpo/agent.token"
    if [ "$AD_PASS_AUTO" = "1" ] && [ -n "$AD_ADMIN_PASS" ]; then
        ui_box_line "Administrator Pass" "${AD_ADMIN_PASS}"
    fi
    printf '  %s╰────────────────────────────────────────────────────────────────────%s\n' "${C_GREEN}" "${C_RESET}"
}

main() {
    preflight_checks
    step_1_identity
    step_2_network
    step_3_api_and_demo
    step_4_review

    export ORG_NAME DC_HOSTNAME DOMAIN REALM WORKGROUP AD_ADMIN_PASS AD_PWD_PROFILE \
           NET_IFACE DC_IP NET_PREFIX SUBNET_ADDR NETMASK GATEWAY DNS_FORWARDER REV_ZONE \
           GPO_API_PORT GPO_API_TLS LOCALE TIMEZONE KEYMAP_CONSOLE KEYMAP_X11 \
           ENABLE_GPO_WIZARD ENABLE_CLIENT_DEPLOY ENABLE_SERVER_OPS USE_SAMBA_BACKPORTS

    # shellcheck source=/dev/null
    source "${MODULES_DIR}/01-samba-ad.sh"
    # shellcheck source=/dev/null
    source "${MODULES_DIR}/02-gpo-api.sh"
    # shellcheck source=/dev/null
    source "${MODULES_DIR}/03-cockpit-plugins.sh"

    run_mod_01_samba_ad
    run_mod_02_gpo_api
    run_mod_03_cockpit_plugins

    if [ "$LOAD_DEMO_DATA" = "1" ] && [ -x "${SERVER_DIR}/scripts/load-demo-data.sh" ]; then
        "${SERVER_DIR}/scripts/load-demo-data.sh" --yes
    fi

    final_health_check
}

main "$@"
