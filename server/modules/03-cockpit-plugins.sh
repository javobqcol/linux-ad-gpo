#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Module 03 (Core): Cockpit Web Admin UI + neutral i18n plugins (ad-directory, plasma-gpo).

run_mod_03_cockpit_plugins() {
    ui_section "Module 3/3" "Cockpit Web UI + AD Directory & Linux GPO Plugins (i18n EN/ES)" \
        "Installing Cockpit and neutral web consoles for Active Directory and KDE Plasma 6 GPOs."

    export DEBIAN_FRONTEND=noninteractive
    ui_run "Installing Cockpit and sshpass" apt-get install -y cockpit sshpass

    local plugins=(ad-directory plasma-gpo client-deploy)
    if [ "${INSTALL_GPO_WIZARD:-1}" != "0" ]; then
        plugins+=(gpo-wizard)
    fi

    local plugin src_dir dst_dir
    for plugin in "${plugins[@]}"; do
        src_dir="${SERVER_DIR}/cockpit/${plugin}"
        dst_dir="/usr/share/cockpit/${plugin}"
        ui_step "Installing Cockpit plugin '${plugin}' -> ${dst_dir}"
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
        ui_ok "Plugin '${plugin}' installed"
    done

    ui_run "Enabling and starting cockpit.socket" systemctl enable --now cockpit.socket
    systemctl try-restart cockpit.service >> "$INSTALL_LOG" 2>&1 || true

    ui_ok "Module 3 complete: Cockpit available at https://${DC_IP}:9090"
}
