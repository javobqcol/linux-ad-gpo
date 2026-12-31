#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Module 03 (Core): Cockpit Web Admin UI + Core plugins (ad-directory, plasma-gpo)
# and opt-in optional Cockpit addons (gpo-wizard, client-deploy, server-ops) managed via linux-ad-gpo-addon.

_install_cockpit_bundle() {
    local src_dir="$1"
    local dst_dir="$2"
    rm -rf "$dst_dir"
    mkdir -p "${dst_dir}/i18n"

    local f
    for f in index.html style.css app.js manifest.json; do
        install -m 0644 -o root -g root "${src_dir}/${f}" "${dst_dir}/${f}"
    done
    install -m 0755 -o root -g root "${src_dir}/backend.py" "${dst_dir}/backend.py"
    for f in "${src_dir}"/i18n/*.json; do
        install -m 0644 -o root -g root "$f" "${dst_dir}/i18n/$(basename "$f")"
    done
}

run_mod_03_cockpit_plugins() {
    ui_section "Module 3/3" "Cockpit Web UI + AD Directory & Linux GPO Plugins (i18n EN/ES)" \
        "Installing Cockpit, core consoles (ad-directory, plasma-gpo), and staging optional addons."

    export DEBIAN_FRONTEND=noninteractive
    ui_run "Installing Cockpit, OpenSSH client, and sshpass" apt-get install -y cockpit openssh-client sshpass

    # 1. Core Cockpit plugins (always installed)
    local plugin
    for plugin in ad-directory plasma-gpo; do
        ui_step "Installing Core Cockpit plugin '${plugin}' -> /usr/share/cockpit/${plugin}"
        _install_cockpit_bundle "${SERVER_DIR}/cockpit/${plugin}" "/usr/share/cockpit/${plugin}"
        ui_ok "Core plugin '${plugin}' installed"
    done

    # 2. Optional Cockpit addons staged under /opt/linux-ad-gpo/cockpit-addons/ (opt-in)
    local addons_root="/opt/linux-ad-gpo/cockpit-addons"
    mkdir -p "$addons_root"
    for plugin in gpo-wizard client-deploy server-ops; do
        if [ -d "${SERVER_DIR}/cockpit/${plugin}" ]; then
            _install_cockpit_bundle "${SERVER_DIR}/cockpit/${plugin}" "${addons_root}/${plugin}"
        fi
    done
    install -m 0755 -o root -g root "${SERVER_DIR}/scripts/addon-ctl.sh" /usr/local/bin/linux-ad-gpo-addon
    ui_ok "Optional addons staged in ${addons_root} (manage via: linux-ad-gpo-addon enable|disable)"

    if [ "${ENABLE_GPO_WIZARD:-0}" = "1" ]; then
        /usr/local/bin/linux-ad-gpo-addon enable gpo-wizard >/dev/null
        ui_ok "Optional addon enabled: gpo-wizard"
    fi
    if [ "${ENABLE_CLIENT_DEPLOY:-0}" = "1" ]; then
        /usr/local/bin/linux-ad-gpo-addon enable client-deploy >/dev/null
        ui_ok "Optional addon enabled: client-deploy"
    fi
    if [ "${ENABLE_SERVER_OPS:-0}" = "1" ]; then
        /usr/local/bin/linux-ad-gpo-addon enable server-ops >/dev/null
        ui_ok "Optional addon enabled: server-ops"
    fi

    # 3. Reuse domain CA-signed TLS certificate for Cockpit (:9090) when available
    if [ -f /etc/linux-ad-gpo/pki/server.crt ] && [ -f /etc/linux-ad-gpo/pki/server.key ]; then
        mkdir -p /etc/cockpit/ws-certs.d
        install -m 0644 -o root -g root /etc/linux-ad-gpo/pki/server.crt /etc/cockpit/ws-certs.d/50-linux-ad-gpo.cert
        install -m 0600 -o root -g root /etc/linux-ad-gpo/pki/server.key /etc/cockpit/ws-certs.d/50-linux-ad-gpo.key
        ui_ok "Cockpit TLS configured with domain CA certificate"
    fi

    ui_run "Enabling and starting cockpit.socket" systemctl enable --now cockpit.socket
    systemctl try-restart cockpit.service >> "$INSTALL_LOG" 2>&1 || true

    ui_ok "Module 3 complete: Cockpit available at https://${DC_IP}:9090"
}
