#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SSH/SCP remote deployment runner (bundles client/agent/*.py tarball + agent.token + ca.pem).

SSH_KEY_FILE="${SSH_KEY_FILE:-$HOME/.ssh/linux_ad_gpo_ed25519}"
DEPLOY_SVC_USER="${DEPLOY_SVC_USER:-linux-ad-gpo-deploy}"

_gpo_ssh_base_opts() {
    SSH_BASE_OPTS=(-o ConnectTimeout=6 -o StrictHostKeyChecking=accept-new)
    if [ -r "$SSH_KEY_FILE" ]; then
        SSH_BASE_OPTS+=(-i "$SSH_KEY_FILE" -o PreferredAuthentications=publickey,password)
    fi
}

_gpo_run_auth_cmd() {
    local pass="$1"
    shift
    if [ -n "$pass" ] && command -v sshpass >/dev/null 2>&1; then
        SSHPASS="$pass" sshpass -e "$@"
        return $?
    fi
    "$@"
}

ensure_local_ssh_key() {
    if [ ! -f "$SSH_KEY_FILE" ]; then
        mkdir -p "$(dirname "$SSH_KEY_FILE")"
        chmod 0700 "$(dirname "$SSH_KEY_FILE")"
        ssh-keygen -t ed25519 -N "" -C "linux-ad-gpo@$(hostname -s 2>/dev/null || echo admin)" -f "$SSH_KEY_FILE" >/dev/null
        chmod 0600 "$SSH_KEY_FILE"
        chmod 0644 "${SSH_KEY_FILE}.pub"
    fi
}

_gpo_resolve_effective_ssh_user() {
    local host="$1" sudo_pass="$2"
    # When no password is provided and the DC SSH key exists, prefer the dedicated
    # password-locked key-only deployment service account (linux-ad-gpo-deploy) if reachable.
    if [ -z "$sudo_pass" ] && [ -r "$SSH_KEY_FILE" ] && [ "$SSH_USER" != "$DEPLOY_SVC_USER" ]; then
        if ssh -T -o BatchMode=yes "${SSH_BASE_OPTS[@]}" "${DEPLOY_SVC_USER}@${host}" 'true' >/dev/null 2>&1; then
            printf '%s' "$DEPLOY_SVC_USER"
            return 0
        fi
    fi
    printf '%s' "$SSH_USER"
}

install_ssh_key_on_host() {
    local host="$1" sudo_pass="$2"
    ensure_local_ssh_key
    local pubkey
    pubkey=$(cat "${SSH_KEY_FILE}.pub")
    _gpo_ssh_base_opts
    echo "▶ [$host] Provisioning key-only service account '${DEPLOY_SVC_USER}' (ed25519 + visudo-validated sudoers)..."
    local remote_setup
    remote_setup='set -euo pipefail
IFS= read -r _P
IFS= read -r _KEY
SVC_USER="'"${DEPLOY_SVC_USER}"'"
SVC_HOME="/var/lib/${SVC_USER}"
_TMP_P=$(mktemp /tmp/gpo_sshkey_XXXXXX.sh)
trap "rm -f \"$_TMP_P\"" EXIT
cat > "$_TMP_P" << "EOF_PROVISION"
set -euo pipefail
export PATH="/usr/sbin:/sbin:/usr/bin:/bin:$PATH"
SVC_USER="$1"
SVC_HOME="$2"
PUBKEY="$3"
if ! id -u "$SVC_USER" >/dev/null 2>&1; then
    useradd --system --create-home --home-dir "$SVC_HOME" --shell /bin/bash -c "linux-ad-gpo deployment service" "$SVC_USER"
fi
# "*" disables password authentication while allowing SSH pubkey auth under UsePAM=yes across Arch/Fedora/Debian/openSUSE
usermod -p "*" -s /bin/bash "$SVC_USER" >/dev/null 2>&1 || true
install -d -m 0700 -o "$SVC_USER" -g "$SVC_USER" "${SVC_HOME}/.ssh"
AK="${SVC_HOME}/.ssh/authorized_keys"
touch "$AK"
chown "$SVC_USER:$SVC_USER" "$AK"
chmod 0600 "$AK"
grep -qxF "$PUBKEY" "$AK" || printf "%s\n" "$PUBKEY" >> "$AK"

# Dedicated sudoers drop-in for key-only service account (never weakens human admin accounts)
TMP_SUDO="/etc/sudoers.d/.40-linux-ad-gpo-deploy.$$.tmp"
trap "rm -f \"$TMP_SUDO\"" EXIT
cat > "$TMP_SUDO" << EOF_SD
# Managed by linux-ad-gpo (key-only deployment service account)
${SVC_USER} ALL=(ALL:ALL) NOPASSWD: ALL
EOF_SD
chown root:root "$TMP_SUDO"
chmod 0440 "$TMP_SUDO"
visudo -cf "$TMP_SUDO" >/dev/null
mv -f "$TMP_SUDO" /etc/sudoers.d/40-linux-ad-gpo-deploy
if command -v restorecon >/dev/null 2>&1; then
    restorecon -RF "${SVC_HOME}/.ssh" /etc/sudoers.d/40-linux-ad-gpo-deploy >/dev/null 2>&1 || true
fi
EOF_PROVISION
chmod 0700 "$_TMP_P"
if [ "$(id -u)" -eq 0 ]; then
    bash "$_TMP_P" "$SVC_USER" "$SVC_HOME" "$_KEY"
elif [ -n "$_P" ]; then
    printf "%s\n" "$_P" | sudo -S -p "" bash "$_TMP_P" "$SVC_USER" "$SVC_HOME" "$_KEY"
else
    sudo -n bash "$_TMP_P" "$SVC_USER" "$SVC_HOME" "$_KEY"
fi
'
    printf '%s\n%s\n' "$sudo_pass" "$pubkey" | _gpo_run_auth_cmd "$sudo_pass" \
        ssh -T "${SSH_BASE_OPTS[@]}" "${SSH_USER}@${host}" "$remote_setup"
}

build_agent_tarball() {
    local out_tgz="$1"
    tar -C "${CLIENT_DIR}" -czf "$out_tgz" agent
}

run_on_host() {
    local host="$1"
    local task_script="$2"
    local sudo_pass="$3"
    local need_agent_bundle="${4:-0}"
    local target_label="${5:-$host}"

    _gpo_ssh_base_opts
    local eff_user
    eff_user=$(_gpo_resolve_effective_ssh_user "$host" "$sudo_pass")
    local -a eff_ssh_opts=("${SSH_BASE_OPTS[@]}")
    if [ -z "$sudo_pass" ]; then
        eff_ssh_opts+=(-o BatchMode=yes)
    fi

    local -a extra_files=()
    local agent_tgz=""
    if [ "$need_agent_bundle" = "1" ]; then
        agent_tgz=$(mktemp /tmp/linux_ad_gpo_agent_XXXXXX.tar.gz)
        build_agent_tarball "$agent_tgz"
        extra_files+=("$agent_tgz")
        if [ -r "${CLIENT_DIR}/agent.token" ]; then
            extra_files+=("${CLIENT_DIR}/agent.token")
        elif [ -r /etc/linux-ad-gpo/agent.token ]; then
            extra_files+=("/etc/linux-ad-gpo/agent.token")
        fi
        if [ -r "${CLIENT_DIR}/ca.pem" ]; then
            extra_files+=("${CLIENT_DIR}/ca.pem")
        elif [ -r /etc/linux-ad-gpo/pki/ca.pem ]; then
            extra_files+=("/etc/linux-ad-gpo/pki/ca.pem")
        fi
    fi

    echo "▶ [$host] Uploading deployment payload (user: ${eff_user})..."
    if [ "${#extra_files[@]}" -gt 0 ]; then
        for f in "${extra_files[@]}"; do
            local dst_name
            dst_name=$(basename "$f")
            [ "$f" = "$agent_tgz" ] && dst_name="linux-ad-gpo-agent.tar.gz"
            if ! _gpo_run_auth_cmd "$sudo_pass" scp "${eff_ssh_opts[@]}" "$f" "${eff_user}@${host}:/tmp/${dst_name}"; then
                [ -n "$agent_tgz" ] && rm -f "$agent_tgz"
                echo "✘ [$host] SCP upload failed for ${dst_name}." >&2
                return 1
            fi
        done
    fi
    [ -n "$agent_tgz" ] && rm -f "$agent_tgz"

    local remote_script="/tmp/linux_ad_gpo_task_$(date +%s)_$$.sh"
    if ! _gpo_run_auth_cmd "$sudo_pass" scp "${eff_ssh_opts[@]}" "$task_script" "${eff_user}@${host}:${remote_script}"; then
        echo "✘ [$host] SCP upload failed for task script." >&2
        return 1
    fi

    echo "▶ [$host] Running tasks remotely..."
    local tmp_out
    tmp_out=$(mktemp /tmp/linux_ad_gpo_out_XXXXXX)
    local remote_adp="/dev/shm/.gpo_adp_$$.tmp"
    local remote_cmd
    remote_cmd="set -e; IFS= read -r _P; IFS= read -r _ADP || true; trap 'rm -f ${remote_adp} '\''${remote_script}'\'' /tmp/linux-ad-gpo-agent.tar.gz /tmp/agent.token /tmp/ca.pem 2>/dev/null || true' EXIT; if [ -n \"\$_ADP\" ]; then (umask 077; printf '%s' \"\$_ADP\" > '${remote_adp}'); unset _ADP; fi; chmod 0700 '${remote_script}'; if [ \"\$(id -u)\" -eq 0 ]; then AD_PASS_FILE='${remote_adp}' TARGET_EQ_NAME='${target_label}' stdbuf -oL -eL bash '${remote_script}' </dev/null; elif [ -n \"\$_P\" ]; then printf '%s\n' \"\$_P\" | sudo -S -p '' env AD_PASS_FILE='${remote_adp}' TARGET_EQ_NAME='${target_label}' bash -c 'exec stdbuf -oL -eL bash \"\$1\" </dev/null' _ '${remote_script}'; else sudo -n env AD_PASS_FILE='${remote_adp}' TARGET_EQ_NAME='${target_label}' stdbuf -oL -eL bash '${remote_script}' </dev/null; fi"

    printf '%s\n%s\n' "$sudo_pass" "${AD_JOIN_PASS:-}" | _gpo_run_auth_cmd "$sudo_pass" \
        ssh -T "${eff_ssh_opts[@]}" "${eff_user}@${host}" "$remote_cmd" 2>&1 | stdbuf -oL -eL tee "$tmp_out"
    local ssh_rc=${PIPESTATUS[1]}
    local output
    output=$(cat "$tmp_out")
    rm -f "$tmp_out"

    if [ "$ssh_rc" -eq 0 ] || { [ "$ssh_rc" -eq 255 ] && grep -qE "Rebooting|Powering off" <<< "$output"; }; then
        return 0
    fi
    return "$ssh_rc"
}
