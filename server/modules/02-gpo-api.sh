#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Module 02 (Core): Internal CA/TLS PKI, Contract v1 directories, linux-ad-gpo-api service, scoped tokens, audit logrotate.

_generate_internal_pki() {
    local pki_dir="/etc/linux-ad-gpo/pki"
    mkdir -p "$pki_dir"
    chown root:linux-ad-gpo "$pki_dir"
    chmod 0750 "$pki_dir"

    # 1. Domain Internal CA (10-year self-signed root)
    if [ ! -f "${pki_dir}/ca.key" ] || [ ! -f "${pki_dir}/ca.pem" ]; then
        ui_step "Generating internal domain CA (${pki_dir}/ca.pem)"
        openssl req -x509 -newkey rsa:4096 -sha256 -days 3650 -nodes \
            -keyout "${pki_dir}/ca.key" \
            -out "${pki_dir}/ca.pem" \
            -subj "/CN=${ORG_NAME} Internal CA/O=${ORG_NAME}" \
            -addext "basicConstraints=critical,CA:TRUE" \
            -addext "keyUsage=critical,keyCertSign,cRLSign" \
            >> "$INSTALL_LOG" 2>&1
        chown root:linux-ad-gpo "${pki_dir}/ca.key" "${pki_dir}/ca.pem"
        chmod 0640 "${pki_dir}/ca.key"
        chmod 0644 "${pki_dir}/ca.pem"
        ui_ok "Internal CA generated (${pki_dir}/ca.pem)"
    else
        ui_info "Existing internal CA preserved (${pki_dir}/ca.pem)"
    fi

    # 2. Server TLS certificate signed by internal CA with full SANs
    if [ ! -f "${pki_dir}/server.key" ] || [ ! -f "${pki_dir}/server.crt" ]; then
        ui_step "Issuing server TLS certificate (${DC_HOSTNAME}.${DOMAIN} / ${DC_IP})"
        local ext_file csr_file
        ext_file=$(mktemp)
        csr_file=$(mktemp)
        cat << EOF_EXT > "$ext_file"
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:${DC_HOSTNAME}.${DOMAIN},DNS:${DC_HOSTNAME},DNS:localhost,IP:${DC_IP},IP:127.0.0.1
EOF_EXT
        openssl req -new -newkey rsa:2048 -nodes \
            -keyout "${pki_dir}/server.key" \
            -out "$csr_file" \
            -subj "/CN=${DC_HOSTNAME}.${DOMAIN}/O=${ORG_NAME}" \
            >> "$INSTALL_LOG" 2>&1
        openssl x509 -req -in "$csr_file" \
            -CA "${pki_dir}/ca.pem" -CAkey "${pki_dir}/ca.key" -CAcreateserial \
            -out "${pki_dir}/server.crt" \
            -days 825 -sha256 -extfile "$ext_file" \
            >> "$INSTALL_LOG" 2>&1
        rm -f "$ext_file" "$csr_file"
        chown root:linux-ad-gpo "${pki_dir}/server.key" "${pki_dir}/server.crt"
        chmod 0640 "${pki_dir}/server.key"
        chmod 0644 "${pki_dir}/server.crt"
        ui_ok "Server TLS certificate issued (${pki_dir}/server.crt)"
    else
        ui_info "Existing server TLS certificate preserved (${pki_dir}/server.crt)"
    fi
}

run_mod_02_gpo_api() {
    ui_section "Module 2/3" "Core GPO API (linux-ad-gpo-api) + Internal PKI + Scoped Tokens" \
        "Deploying Contract v1 directories, HTTPS certificates, token store, audit logging, and systemd service."

    export DEBIAN_FRONTEND=noninteractive
    ui_run "Ensuring Python 3, Pillow, OpenSSL, Git, and logrotate are installed" \
        apt-get install -y python3 python3-pil openssl git logrotate

    # Create shared service group for Contract v1 read access by extensions
    if ! getent group linux-ad-gpo >/dev/null 2>&1; then
        groupadd --system linux-ad-gpo
        ui_ok "Created system group 'linux-ad-gpo'"
    fi

    # Contract v1 directory layout
    mkdir -p \
        /etc/linux-ad-gpo/pki \
        /etc/linux-ad-gpo/tokens.d \
        /etc/linux-ad-gpo/extensions.d \
        /etc/linux-ad-gpo/backup-include.d \
        /opt/linux-ad-gpo/server/api \
        /var/lib/linux-ad-gpo/inventory \
        /var/log/linux-ad-gpo \
        "/var/lib/samba/sysvol/${DOMAIN}/linux-gpo/policies"

    chown root:linux-ad-gpo /etc/linux-ad-gpo /etc/linux-ad-gpo/tokens.d /var/lib/linux-ad-gpo /var/lib/linux-ad-gpo/inventory /var/log/linux-ad-gpo
    chmod 0750 /etc/linux-ad-gpo /etc/linux-ad-gpo/tokens.d /var/lib/linux-ad-gpo/inventory /var/log/linux-ad-gpo
    chmod 0755 /etc/linux-ad-gpo/extensions.d /var/lib/linux-ad-gpo

    # Install Python API package
    ui_step "Installing server/api package into /opt/linux-ad-gpo/server/"
    install -m 0644 -o root -g root "${SERVER_DIR}/__init__.py" /opt/linux-ad-gpo/server/__init__.py
    local pyf
    for pyf in "${SERVER_DIR}"/api/*.py; do
        install -m 0644 -o root -g root "$pyf" "/opt/linux-ad-gpo/server/api/$(basename "$pyf")"
    done
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/token-ctl.sh" /usr/local/bin/linux-ad-gpo-token
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/share-ctl.sh" /usr/local/bin/linux-ad-gpo-share
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/ext-ctl.sh" /usr/local/bin/linux-ad-gpo-ext
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/backup-dc.sh" /usr/local/bin/linux-ad-gpo-backup
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/restore-dc.sh" /usr/local/bin/linux-ad-gpo-restore
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/add-replica-dc.sh" /usr/local/bin/linux-ad-gpo-add-replica
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/add-file-server.sh" /usr/local/bin/linux-ad-gpo-add-fileserver
    # Install man page linux-ad-gpo(8) and command aliases
    local man_src="${SERVER_DIR}/../docs/man/linux-ad-gpo.8"
    if [ -f "$man_src" ]; then
        install -d -m 0755 /usr/local/share/man/man8
        install -m 0644 -o root -g root "$man_src" /usr/local/share/man/man8/linux-ad-gpo.8
        local alias_cmd
        for alias_cmd in linux-ad-gpo-token linux-ad-gpo-share linux-ad-gpo-addon linux-ad-gpo-ext linux-ad-gpo-sync; do
            printf '.so man8/linux-ad-gpo.8\n' > "/usr/local/share/man/man8/${alias_cmd}.8"
            chmod 0644 "/usr/local/share/man/man8/${alias_cmd}.8"
            chown root:root "/usr/local/share/man/man8/${alias_cmd}.8"
        done
        if command -v mandb >/dev/null 2>&1; then
            mandb -q /usr/local/share/man >/dev/null 2>&1 || true
        fi
    fi
    # Install workstation deployment bundle for client-deploy Cockpit plugin (R-22)
    local repo_client_dir="${SERVER_DIR}/../client"
    if [ -f "${repo_client_dir}/deploy.sh" ]; then
        install -d -m 0755 /opt/linux-ad-gpo/client/lib /opt/linux-ad-gpo/client/agent
        install -m 0755 -o root -g root "${repo_client_dir}/deploy.sh" /opt/linux-ad-gpo/client/deploy.sh
        local cf
        for cf in "${repo_client_dir}"/lib/*.sh; do
            install -m 0644 -o root -g root "$cf" "/opt/linux-ad-gpo/client/lib/$(basename "$cf")"
        done
        for cf in "${repo_client_dir}"/agent/*.py; do
            install -m 0644 -o root -g root "$cf" "/opt/linux-ad-gpo/client/agent/$(basename "$cf")"
        done
    fi
    ui_ok "Core API package, client bundle, and CLI helpers installed"

    # Generate internal PKI if TLS enabled
    if [ "${GPO_API_TLS:-1}" = "1" ]; then
        _generate_internal_pki
    fi

    # Guard against headless localectl placeholders such as "(unset)" or "n/a" (R-24)
    case "${LOCALE:-}" in ""|"(unset)"|"n/a"|"N/A"|"none") LOCALE="en_US.UTF-8" ;; esac
    case "${TIMEZONE:-}" in ""|"(unset)"|"n/a"|"N/A"|"none") TIMEZONE="UTC" ;; esac
    case "${KEYMAP_CONSOLE:-}" in ""|"(unset)"|"n/a"|"N/A"|"none") KEYMAP_CONSOLE="us" ;; esac
    case "${KEYMAP_X11:-}" in ""|"(unset)"|"n/a"|"N/A"|"none") KEYMAP_X11="us" ;; esac

    # Write Contract v1 discovery file /etc/linux-ad-gpo/server.conf
    ui_step "Writing /etc/linux-ad-gpo/server.conf (0640 root:linux-ad-gpo)"
    cat << EOF_CONF > /etc/linux-ad-gpo/server.conf
# linux-ad-gpo Core Server Configuration (Extension Contract v1)
CONTRACT_VERSION="1.0"
ORG_NAME="${ORG_NAME}"
DOMAIN="${DOMAIN}"
REALM="${REALM}"
WORKGROUP="${WORKGROUP}"
DC_HOSTNAME="${DC_HOSTNAME}"
DC_ROLE="${DC_ROLE:-primary}"
DC_SERVERS="${DC_HOSTNAME}.${DOMAIN}"
SERVER_IP="${DC_IP}"
GPO_API_BIND="0.0.0.0"
GPO_API_PORT="${GPO_API_PORT}"
GPO_API_TLS="${GPO_API_TLS}"
GPO_API_REQUIRE_TOKEN="1"
LOCALE="${LOCALE}"
TIMEZONE="${TIMEZONE}"
KEYMAP_CONSOLE="${KEYMAP_CONSOLE}"
KEYMAP_X11="${KEYMAP_X11}"
EOF_CONF
    chown root:linux-ad-gpo /etc/linux-ad-gpo/server.conf
    chmod 0640 /etc/linux-ad-gpo/server.conf
    ui_ok "/etc/linux-ad-gpo/server.conf ready"

    # Provision default agent scoped token (idempotent)
    if [ ! -f /etc/linux-ad-gpo/tokens.d/agent-default.json ]; then
        ui_step "Creating initial scoped agent token (agent-default)"
        /usr/local/bin/linux-ad-gpo-token create agent-default agent --out /etc/linux-ad-gpo/agent.token >> "$INSTALL_LOG" 2>&1
        chown root:root /etc/linux-ad-gpo/agent.token
        chmod 0600 /etc/linux-ad-gpo/agent.token
        chown root:linux-ad-gpo /etc/linux-ad-gpo/tokens.d/agent-default.json
        chmod 0640 /etc/linux-ad-gpo/tokens.d/agent-default.json
        ui_ok "Agent token created (/etc/linux-ad-gpo/agent.token, 0600 root:root)"
    else
        ui_info "Existing agent-default token preserved"
    fi

    # Install hardened systemd unit for linux-ad-gpo-api
    ui_step "Installing linux-ad-gpo-api.service"
    cat << 'EOF_UNIT' > /etc/systemd/system/linux-ad-gpo-api.service
[Unit]
Description=linux-ad-gpo Core GPO & Directory REST API (Contract v1)
After=network-online.target samba-ad-dc.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/linux-ad-gpo
Environment=PYTHONPATH=/opt/linux-ad-gpo
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m server.api.server --config /etc/linux-ad-gpo/server.conf
Restart=on-failure
RestartSec=3

# Service hardening (compatible with sam.ldb ldbsearch and inventory/audit writes)
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
EOF_UNIT
    chmod 0644 /etc/systemd/system/linux-ad-gpo-api.service

    # Logrotate for JSONL audit log
    cat << 'EOF_LOGROT' > /etc/logrotate.d/linux-ad-gpo
/var/log/linux-ad-gpo/audit.jsonl {
    weekly
    rotate 12
    compress
    delaycompress
    missingok
    notifempty
    create 0640 root linux-ad-gpo
}
EOF_LOGROT
    chmod 0644 /etc/logrotate.d/linux-ad-gpo

    ui_run "Enabling and starting linux-ad-gpo-api.service" \
        bash -c "systemctl daemon-reload && systemctl enable --now linux-ad-gpo-api.service && systemctl restart linux-ad-gpo-api.service"

    ui_ok "Module 2 complete: Core API active on port ${GPO_API_PORT} (TLS=${GPO_API_TLS})"
}
