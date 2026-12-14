#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SSH/SCP remote deployment runner (bundles client/agent/*.py tarball + agent.token + ca.pem).

SSH_KEY_FILE="${SSH_KEY_FILE:-$HOME/.ssh/linux_ad_gpo_ed25519}"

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

install_ssh_key_on_host() {
    local host="$1" sudo_pass="$2"
    ensure_local_ssh_key
    local pubkey
    pubkey=$(cat "${SSH_KEY_FILE}.pub")
    _gpo_ssh_base_opts
    echo "▶ [$host] Installing SSH public key (ed25519) for ${SSH_USER}..."
    printf '%s\n' "$pubkey" | _gpo_run_auth_cmd "$sudo_pass" \
        ssh -T "${SSH_BASE_OPTS[@]}" "${SSH_USER}@${host}" \
        'mkdir -p ~/.ssh && chmod 0700 ~/.ssh && touch ~/.ssh/authorized_keys && chmod 0600 ~/.ssh/authorized_keys && IFS= read -r k && (grep -qxF "$k" ~/.ssh/authorized_keys || printf "%s\n" "$k" >> ~/.ssh/authorized_keys)'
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

    echo "▶ [$host] Uploading deployment payload..."
    if [ "${#extra_files[@]}" -gt 0 ]; then
        for f in "${extra_files[@]}"; do
            local dst_name
            dst_name=$(basename "$f")
            [ "$f" = "$agent_tgz" ] && dst_name="linux-ad-gpo-agent.tar.gz"
            if ! _gpo_run_auth_cmd "$sudo_pass" scp "${SSH_BASE_OPTS[@]}" "$f" "${SSH_USER}@${host}:/tmp/${dst_name}"; then
                [ -n "$agent_tgz" ] && rm -f "$agent_tgz"
                echo "✘ [$host] SCP upload failed for ${dst_name}." >&2
                return 1
            fi
        done
    fi
    [ -n "$agent_tgz" ] && rm -f "$agent_tgz"

    local remote_script="/tmp/linux_ad_gpo_task_$(date +%s)_$$.sh"
    if ! _gpo_run_auth_cmd "$sudo_pass" scp "${SSH_BASE_OPTS[@]}" "$task_script" "${SSH_USER}@${host}:${remote_script}"; then
        echo "✘ [$host] SCP upload failed for task script." >&2
        return 1
    fi

    echo "▶ [$host] Running tasks remotely..."
    local tmp_out
    tmp_out=$(mktemp /tmp/linux_ad_gpo_out_XXXXXX)
    local remote_adp="/dev/shm/.gpo_adp_$$.tmp"
    local remote_cmd
    remote_cmd="set -e; IFS= read -r _P; IFS= read -r _ADP || true; trap 'rm -f ${remote_adp} '\''${remote_script}'\'' /tmp/linux-ad-gpo-agent.tar.gz /tmp/agent.token /tmp/ca.pem 2>/dev/null || true' EXIT; if [ -n \"\$_ADP\" ]; then (umask 077; printf '%s' \"\$_ADP\" > '${remote_adp}'); unset _ADP; fi; chmod 0700 '${remote_script}'; printf '%s\n' \"\$_P\" | sudo -S -p '' env AD_PASS_FILE='${remote_adp}' TARGET_EQ_NAME='${target_label}' bash -c 'exec stdbuf -oL -eL bash \"\$1\" </dev/null' _ '${remote_script}'"

    printf '%s\n%s\n' "$sudo_pass" "${AD_JOIN_PASS:-}" | _gpo_run_auth_cmd "$sudo_pass" \
        ssh -T "${SSH_BASE_OPTS[@]}" "${SSH_USER}@${host}" "$remote_cmd" 2>&1 | stdbuf -oL -eL tee "$tmp_out"
    local ssh_rc=${PIPESTATUS[1]}
    local output
    output=$(cat "$tmp_out")
    rm -f "$tmp_out"

    if [ "$ssh_rc" -eq 0 ] || { [ "$ssh_rc" -eq 255 ] && grep -qE "Rebooting|Powering off" <<< "$output"; }; then
        return 0
    fi
    return "$ssh_rc"
}
