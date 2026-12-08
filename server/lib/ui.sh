#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Terminal UI helpers, logging, and password utilities for linux-ad-gpo server installer.

if [ -t 1 ] && [ "${TERM:-dumb}" != "dumb" ]; then
    C_RESET=$'\033[0m'
    C_BOLD=$'\033[1m'
    C_DIM=$'\033[2m'
    C_RED=$'\033[1;31m'
    C_GREEN=$'\033[1;32m'
    C_YELLOW=$'\033[1;33m'
    C_BLUE=$'\033[1;34m'
    C_MAGENTA=$'\033[1;35m'
    C_CYAN=$'\033[1;36m'
    C_WHITE=$'\033[1;37m'
    C_GRAY=$'\033[0;90m'
else
    C_RESET="" C_BOLD="" C_DIM="" C_RED="" C_GREEN="" C_YELLOW=""
    C_BLUE="" C_MAGENTA="" C_CYAN="" C_WHITE="" C_GRAY=""
fi

INSTALL_LOG="${INSTALL_LOG:-/var/log/linux-ad-gpo-install.log}"

ui_log_init() {
    mkdir -p "$(dirname "$INSTALL_LOG")" 2>/dev/null || true
    touch "$INSTALL_LOG" 2>/dev/null || true
    chmod 0600 "$INSTALL_LOG" 2>/dev/null || true
    {
        echo "============================================================"
        echo "linux-ad-gpo Server Installer — Start: $(date '+%Y-%m-%d %H:%M:%S')"
        echo "============================================================"
    } >> "$INSTALL_LOG" 2>/dev/null || true
}

ui_banner() {
    clear 2>/dev/null || true
    printf '%s\n' "${C_CYAN}╭──────────────────────────────────────────────────────────────────────╮${C_RESET}"
    printf '%s\n' "${C_CYAN}│${C_RESET}  ${C_BOLD}${C_WHITE}$(t banner_title)${C_RESET}"
    printf '%s\n' "${C_CYAN}│${C_RESET}  ${C_GRAY}$(t banner_sub)${C_RESET}"
    printf '%s\n' "${C_CYAN}│${C_RESET}  ${C_DIM}Open-Source Enterprise Platform — GNU GPL v3 (GPL-3.0-or-later)${C_RESET}"
    printf '%s\n' "${C_CYAN}╰──────────────────────────────────────────────────────────────────────╯${C_RESET}"
    echo ""
}

ui_section() {
    local badge="$1" title="$2" subtitle="${3:-}"
    echo ""
    printf '%s\n' "${C_BLUE}━━━ ${C_CYAN}[${badge}]${C_BLUE} ${C_WHITE}${title}${C_BLUE} ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${C_RESET}"
    [ -n "$subtitle" ] && printf '  %s\n' "${C_GRAY}${subtitle}${C_RESET}"
    echo ""
}

ui_step() {
    local msg="$1"
    printf '  %s▶%s %s%s%s\n' "${C_CYAN}" "${C_RESET}" "${C_BOLD}" "$msg" "${C_RESET}"
    echo "[STEP] $(date '+%H:%M:%S') $msg" >> "$INSTALL_LOG" 2>/dev/null || true
}

ui_info() {
    printf '  %sℹ%s %s\n' "${C_BLUE}" "${C_RESET}" "$1"
    echo "[INFO] $1" >> "$INSTALL_LOG" 2>/dev/null || true
}

ui_ok() {
    printf '  %s✔%s %s%s%s\n' "${C_GREEN}" "${C_RESET}" "${C_GREEN}" "$1" "${C_RESET}"
    echo "[OK]   $1" >> "$INSTALL_LOG" 2>/dev/null || true
}

ui_warn() {
    printf '  %s⚠%s %s%s%s\n' "${C_YELLOW}" "${C_RESET}" "${C_YELLOW}" "$1" "${C_RESET}"
    echo "[WARN] $1" >> "$INSTALL_LOG" 2>/dev/null || true
}

ui_err() {
    printf '  %s✘%s %s%s%s\n' "${C_RED}" "${C_RESET}" "${C_RED}" "$1" "${C_RESET}" >&2
    echo "[ERR]  $1" >> "$INSTALL_LOG" 2>/dev/null || true
}

ui_hint() {
    printf '    %s%s%s\n' "${C_GRAY}" "$1" "${C_RESET}"
}

ui_run() {
    local desc="$1"
    shift
    ui_step "$desc"
    local safe_cmd="$*"
    safe_cmd="${safe_cmd//--adminpass=[^ ]*/--adminpass=***}"
    echo "+ ${safe_cmd}" >> "$INSTALL_LOG" 2>/dev/null || true
    if "$@" >> "$INSTALL_LOG" 2>&1; then
        ui_ok "$desc"
        return 0
    else
        local rc=$?
        ui_err "$(t err_cmd_failed): $desc (exit $rc)"
        echo ""
        printf '  %s%s (%s):%s\n' "${C_YELLOW}" "$(t err_last_lines)" "$INSTALL_LOG" "${C_RESET}"
        printf '%s\n' "${C_GRAY}  ------------------------------------------------------------${C_RESET}"
        tail -n 20 "$INSTALL_LOG" 2>/dev/null | sed 's/^/  | /' || true
        printf '%s\n' "${C_GRAY}  ------------------------------------------------------------${C_RESET}"
        return "$rc"
    fi
}

ui_gen_password() {
    local length="${1:-16}"
    python3 - "$length" << 'PYPASS'
import secrets, string, sys
n = max(12, int(sys.argv[1]))
pool = string.ascii_letters + string.digits
body = "".join(secrets.choice(pool) for _ in range(n - 4))
print(f"Ad{body}9!")
PYPASS
}

ui_ask() {
    local var_name="$1" prompt="$2" default_val="$3" help_text="${4:-}"
    if [ "${NON_INTERACTIVE:-0}" = "1" ]; then
        printf -v "$var_name" '%s' "$default_val"
        return 0
    fi
    local answer=""
    [ -n "$help_text" ] && ui_hint "$help_text"
    printf '  %s?%s %s %s[%s]%s: ' "${C_MAGENTA}" "${C_RESET}" "$prompt" "${C_CYAN}" "$default_val" "${C_RESET}"
    IFS= read -r answer || true
    [ -z "$answer" ] && answer="$default_val"
    printf -v "$var_name" '%s' "$answer"
}

ui_confirm() {
    local prompt="$1" default_ans="${2:-N}"
    if [ "${NON_INTERACTIVE:-0}" = "1" ]; then
        case "$default_ans" in y|Y|s|S) return 0 ;; *) return 1 ;; esac
    fi
    local tag ans
    case "$default_ans" in
        y|Y|s|S) tag="Y/n" ;;
        *) tag="y/N" ;;
    esac
    printf '  %s?%s %s %s[%s]%s: ' "${C_MAGENTA}" "${C_RESET}" "$prompt" "${C_CYAN}" "$tag" "${C_RESET}"
    IFS= read -r ans || true
    ans="${ans:-$default_ans}"
    case "$ans" in
        s|S|si|SI|sí|SÍ|y|Y|yes|YES) return 0 ;;
        *) return 1 ;;
    esac
}

ui_validate_ad_password() {
    local pwd="$1"
    [ "${#pwd}" -ge 8 ] || return 1
    local score=0
    [[ "$pwd" =~ [a-z] ]] && score=$((score + 1))
    [[ "$pwd" =~ [A-Z] ]] && score=$((score + 1))
    [[ "$pwd" =~ [0-9] ]] && score=$((score + 1))
    [[ "$pwd" =~ [^a-zA-Z0-9] ]] && score=$((score + 1))
    [ "$score" -ge 3 ]
}

ui_box_line() {
    local label="$1" value="$2"
    printf '  %s│%s %-22s %s%s%s\n' "${C_CYAN}" "${C_RESET}" "${label}:" "${C_WHITE}" "$value" "${C_RESET}"
}
