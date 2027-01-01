#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Installs the modular linux-ad-gpo Python workstation agent and all 5 Contract v1 *.d/ hooks.

payload_gpo_agent() {
    local scheme="https"
    [ "${GPO_API_TLS:-1}" = "0" ] && scheme="http"
    local port="${GPO_API_PORT:-8760}"

    # Build comma-separated API_URLS list from DC_SERVERS (with SERVER_IP fallback)
    local api_urls=""
    local dc
    for dc in ${DC_SERVERS:-}; do
        [ -n "$api_urls" ] && api_urls+=","
        api_urls+="${scheme}://${dc}:${port}"
    done
    if [ -n "${SERVER_IP:-}" ]; then
        if [[ ",${api_urls}," != *",${scheme}://${SERVER_IP}:${port},"* ]]; then
            [ -n "$api_urls" ] && api_urls+=","
            api_urls+="${scheme}://${SERVER_IP}:${port}"
        fi
    fi

    cat << EOF_AGENT_VARS
GPO_API_URLS="${api_urls}"
DOMAIN="${DOMAIN}"
REALM="${REALM}"
EOF_AGENT_VARS

    cat << 'EOF_AGENT_BODY'
set -euo pipefail

echo "[$_GPO_H] ── Installing linux-ad-gpo workstation agent & Contract v1 hooks ──"

gpo_pkg_install shares curl flatpak nss_tools

# 1. Install modular Python agent package (with automatic rollback on failure, R-33)
install -d -m 0755 /usr/local/lib/linux-ad-gpo
if [ ! -r /tmp/linux-ad-gpo-agent.tar.gz ]; then
    echo "[$_GPO_H] ERROR: /tmp/linux-ad-gpo-agent.tar.gz not uploaded." >&2
    exit 1
fi
_AGENT_DIR="/usr/local/lib/linux-ad-gpo/agent"
_AGENT_BAK="/usr/local/lib/linux-ad-gpo/agent.bak"
rm -rf "$_AGENT_BAK"
if [ -d "$_AGENT_DIR" ]; then
    mv "$_AGENT_DIR" "$_AGENT_BAK"
fi
if tar -C /usr/local/lib/linux-ad-gpo -xzf /tmp/linux-ad-gpo-agent.tar.gz \
    && chmod -R a+rX "$_AGENT_DIR" \
    && PYTHONPATH=/usr/local/lib/linux-ad-gpo python3 -c "import agent.sync" >/dev/null 2>&1; then
    rm -rf "$_AGENT_BAK"
else
    echo "[$_GPO_H] ERROR: New agent failed verification — rolling back previous version." >&2
    rm -rf "$_AGENT_DIR"
    [ -d "$_AGENT_BAK" ] && mv "$_AGENT_BAK" "$_AGENT_DIR"
    exit 1
fi

# 2. Configuration, token, and Domain CA certificate
install -d -m 0755 /etc/linux-ad-gpo /etc/linux-ad-gpo/xdg-layers.d /var/cache/linux-ad-gpo /usr/local/share/backgrounds

if [ -r /tmp/agent.token ]; then
    install -m 0600 -o root -g root /tmp/agent.token /etc/linux-ad-gpo/agent.token
fi

if [ -r /tmp/ca.pem ]; then
    install -m 0644 -o root -g root /tmp/ca.pem /etc/linux-ad-gpo/ca.pem
    # Trust domain CA system-wide so curl, Firefox/Chrome, and Qt/SDDM validate internal HTTPS
    if [ -d /usr/local/share/ca-certificates ] && command -v update-ca-certificates >/dev/null 2>&1; then
        cp -f /etc/linux-ad-gpo/ca.pem /usr/local/share/ca-certificates/linux-ad-gpo-ca.crt
        update-ca-certificates >/dev/null 2>&1 || true
    elif [ -d /etc/pki/ca-trust/source/anchors ] && command -v update-ca-trust >/dev/null 2>&1; then
        cp -f /etc/linux-ad-gpo/ca.pem /etc/pki/ca-trust/source/anchors/linux-ad-gpo-ca.crt
        update-ca-trust extract >/dev/null 2>&1 || true
    elif command -v trust >/dev/null 2>&1; then
        trust anchor --store /etc/linux-ad-gpo/ca.pem >/dev/null 2>&1 || true
        command -v update-ca-trust >/dev/null 2>&1 && update-ca-trust >/dev/null 2>&1 || true
    fi
    # Also register domain CA in system NSS DB for Chromium/Chrome (especially Debian)
    if command -v certutil >/dev/null 2>&1; then
        mkdir -p /etc/pki/nssdb
        if [ ! -f /etc/pki/nssdb/cert9.db ]; then
            certutil -N --empty-password -d sql:/etc/pki/nssdb >/dev/null 2>&1 || true
        fi
        certutil -D -n "linux-ad-gpo-ca" -d sql:/etc/pki/nssdb >/dev/null 2>&1 || true
        certutil -A -n "linux-ad-gpo-ca" -t "C,," -i /etc/linux-ad-gpo/ca.pem -d sql:/etc/pki/nssdb >/dev/null 2>&1 || true
        chmod 0644 /etc/pki/nssdb/*.db 2>/dev/null || true
    fi
fi

cat > /etc/linux-ad-gpo/agent.conf << EOF_ACONF
API_URLS="${GPO_API_URLS}"
DOMAIN="${DOMAIN}"
REALM="${REALM}"
CA_CERT="/etc/linux-ad-gpo/ca.pem"
TOKEN_FILE="/etc/linux-ad-gpo/agent.token"
RUN_DIR="/run/linux-ad-gpo"
CACHE_DIR="/var/cache/linux-ad-gpo"
BACKGROUNDS_DIR="/usr/local/share/backgrounds"
EOF_ACONF
chmod 0644 /etc/linux-ad-gpo/agent.conf

# 3. Runtime directory hierarchy (Contract v1)
cat > /etc/tmpfiles.d/linux-ad-gpo.conf << 'EOF_TMPF'
d /run/linux-ad-gpo 0755 root root -
d /run/linux-ad-gpo/xdg 0755 root root -
d /run/linux-ad-gpo/guards 0755 root root -
d /run/linux-ad-gpo/state 0755 root root -
d /run/linux-ad-gpo/firefox-policies.d 0755 root root -
d /run/linux-ad-gpo/inventory.d 0755 root root -
d /run/linux-ad-gpo/shares 0755 root root -
EOF_TMPF
systemd-tmpfiles --create /etc/tmpfiles.d/linux-ad-gpo.conf >/dev/null 2>&1 || mkdir -p \
    /run/linux-ad-gpo/{xdg,guards,state,firefox-policies.d,inventory.d,shares}

# 4. CLI wrappers
cat > /usr/local/bin/linux-ad-gpo-sync << 'EOF_SYNC_BIN'
#!/usr/bin/env bash
export PYTHONPATH="/usr/local/lib/linux-ad-gpo"
exec python3 -m agent.sync "$@"
EOF_SYNC_BIN
chmod 0755 /usr/local/bin/linux-ad-gpo-sync

# Contract v1 Hook #2: Firefox drop-in merger
cat > /usr/local/bin/linux-ad-gpo-merge-firefox << 'EOF_FF_BIN'
#!/usr/bin/env bash
export PYTHONPATH="/usr/local/lib/linux-ad-gpo"
exec python3 -m agent.sync --merge-firefox "$@"
EOF_FF_BIN
chmod 0755 /usr/local/bin/linux-ad-gpo-merge-firefox

# Contract v1 Hook #4 helpers: Polkit USB & NetworkManager policy checks
cat > /usr/local/bin/linux-ad-gpo-check-usb << 'EOF_USB_BIN'
#!/usr/bin/env bash
export PYTHONPATH="/usr/local/lib/linux-ad-gpo"
exec python3 -m agent.sync --check-usb "${1:-}"
EOF_USB_BIN
chmod 0755 /usr/local/bin/linux-ad-gpo-check-usb

cat > /usr/local/bin/linux-ad-gpo-check-network << 'EOF_NET_BIN'
#!/usr/bin/env bash
export PYTHONPATH="/usr/local/lib/linux-ad-gpo"
exec python3 -m agent.sync --check-network "${1:-}"
EOF_NET_BIN
chmod 0755 /usr/local/bin/linux-ad-gpo-check-network

# 5. Contract v1 Hook #1: Layered XDG config/data hierarchy (/etc/linux-ad-gpo/xdg-layers.d/*.conf)
cat > /etc/linux-ad-gpo/xdg-layers.d/50-core.conf << 'EOF_XDG_CORE'
/run/linux-ad-gpo/xdg/${USER}
EOF_XDG_CORE

XDG_LOADER='#!/usr/bin/env sh
# linux-ad-gpo Contract v1 — dynamic XDG layer loader
if [ -n "${USER:-}" ] && [ -d /etc/linux-ad-gpo/xdg-layers.d ]; then
    _gpo_cfg=""
    _gpo_data=""
    for _f in /etc/linux-ad-gpo/xdg-layers.d/*.conf; do
        [ -r "$_f" ] || continue
        while IFS= read -r _line || [ -n "$_line" ]; do
            case "$_line" in
                ""|\#*) continue ;;
            esac
            _dir=$(printf "%s" "$_line" | sed "s|\${USER}|${USER}|g")
            [ -n "$_dir" ] || continue
            _gpo_cfg="${_gpo_cfg:+${_gpo_cfg}:}${_dir}"
            _gpo_data="${_gpo_data:+${_gpo_data}:}${_dir}/share"
        done < "$_f"
    done
    if [ -n "$_gpo_cfg" ]; then
        XDG_CONFIG_DIRS="${_gpo_cfg}:${XDG_CONFIG_DIRS:-/etc/xdg}"
        export XDG_CONFIG_DIRS
    fi
    if [ -n "$_gpo_data" ]; then
        XDG_DATA_DIRS="${_gpo_data}:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
        export XDG_DATA_DIRS
    fi
    unset _gpo_cfg _gpo_data _f _line _dir
fi
'
install -d -m 0755 /etc/profile.d /etc/xdg/plasma-workspace/env /etc/systemd/user-environment-generators
printf '%s' "$XDG_LOADER" > /etc/profile.d/linux-ad-gpo-xdg.sh
printf '%s' "$XDG_LOADER" > /etc/xdg/plasma-workspace/env/linux-ad-gpo-xdg.sh
chmod 0755 /etc/profile.d/linux-ad-gpo-xdg.sh /etc/xdg/plasma-workspace/env/linux-ad-gpo-xdg.sh

cat > /etc/systemd/user-environment-generators/90-linux-ad-gpo-xdg << 'EOF_XDG_GEN'
#!/usr/bin/env sh
# linux-ad-gpo Contract v1 — systemd user environment generator (GNOME Wayland / Plasma 6)
_user="${USER:-$(id -un 2>/dev/null || true)}"
[ -n "$_user" ] && [ -d /etc/linux-ad-gpo/xdg-layers.d ] || exit 0
_gpo_cfg=""
_gpo_data=""
for _f in /etc/linux-ad-gpo/xdg-layers.d/*.conf; do
    [ -r "$_f" ] || continue
    while IFS= read -r _line || [ -n "$_line" ]; do
        case "$_line" in
            ""|\#*) continue ;;
        esac
        _dir=$(printf "%s" "$_line" | sed "s|\${USER}|${_user}|g")
        [ -n "$_dir" ] || continue
        _gpo_cfg="${_gpo_cfg:+${_gpo_cfg}:}${_dir}"
        _gpo_data="${_gpo_data:+${_gpo_data}:}${_dir}/share"
    done < "$_f"
done
if [ -n "$_gpo_cfg" ]; then
    case ":${XDG_CONFIG_DIRS:-}:" in
        *":${_gpo_cfg}:"*) ;;
        *) printf 'XDG_CONFIG_DIRS=%s\n' "${_gpo_cfg}:${XDG_CONFIG_DIRS:-/etc/xdg}" ;;
    esac
fi
if [ -n "$_gpo_data" ]; then
    case ":${XDG_DATA_DIRS:-}:" in
        *":${_gpo_data}:"*) ;;
        *) printf 'XDG_DATA_DIRS=%s\n' "${_gpo_data}:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}" ;;
    esac
fi
EOF_XDG_GEN
chmod 0755 /etc/systemd/user-environment-generators/90-linux-ad-gpo-xdg

# 6. Contract v1 Hook #3: Non-destructive execution guards (/run/linux-ad-gpo/guards/$USER/<app>.*)
#    Always create the 3 Contract v1 KDE guards; also create GNOME guards when the binary exists in /usr/bin/.
_guard_apps=(konsole plasma-discover systemsettings)
for _gapp in gnome-control-center gnome-software kgx gnome-terminal ptyxis; do
    [ -x "/usr/bin/${_gapp}" ] && _guard_apps+=("${_gapp}")
done
for app in "${_guard_apps[@]}"; do
    cat > "/usr/local/bin/${app}" << EOF_GUARD
#!/usr/bin/env bash
_USER="\${USER:-\$(id -un)}"
_GDIR="/run/linux-ad-gpo/guards/\${_USER}"
if [ -d "\$_GDIR" ]; then
    shopt -s nullglob
    _guards=("\$_GDIR/${app}."*)
    shopt -u nullglob
    if [ "\${#_guards[@]}" -gt 0 ]; then
        _msg=\$(head -n 1 "\${_guards[0]}" 2>/dev/null || true)
        [ -z "\$_msg" ] && _msg="Application '${app}' is restricted by administrator policy."
        if [ -n "\${DISPLAY:-\${WAYLAND_DISPLAY:-}}" ] && command -v kdialog >/dev/null 2>&1; then
            kdialog --title "Policy Restriction" --sorry "\$_msg" >/dev/null 2>&1 || true
        elif [ -n "\${DISPLAY:-\${WAYLAND_DISPLAY:-}}" ] && command -v zenity >/dev/null 2>&1; then
            zenity --error --title="Policy Restriction" --text="\$_msg" >/dev/null 2>&1 || true
        elif [ -n "\${DISPLAY:-\${WAYLAND_DISPLAY:-}}" ] && command -v notify-send >/dev/null 2>&1; then
            notify-send -u critical "Policy Restriction" "\$_msg" >/dev/null 2>&1 || true
        else
            echo "\$_msg" >&2
        fi
        exit 1
    fi
fi
exec /usr/bin/${app} "\$@"
EOF_GUARD
    chmod 0755 "/usr/local/bin/${app}"
done

# 7. Contract v1 Hook #4: Neutral Polkit USB storage rule (49-linux-ad-gpo-usb.rules)
install -d -m 0755 /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/49-linux-ad-gpo-usb.rules << 'EOF_POLKIT'
// linux-ad-gpo Contract v1 — neutral per-user USB storage policy
// Extensions may place higher-priority rules in 20-<ext>-usb.rules.
polkit.addRule(function(action, subject) {
    if (action.id.indexOf("org.freedesktop.udisks2.filesystem-mount") === 0 ||
        action.id.indexOf("org.freedesktop.udisks2.encrypted-unlock") === 0) {
        if (!subject.user || subject.user === "root") {
            return polkit.Result.NOT_HANDLED;
        }
        try {
            polkit.spawn(["/usr/local/bin/linux-ad-gpo-check-usb", subject.user]);
            return polkit.Result.NOT_HANDLED;
        } catch (e) {
            return polkit.Result.NO;
        }
    }
    return polkit.Result.NOT_HANDLED;
});
EOF_POLKIT
chmod 0644 /etc/polkit-1/rules.d/49-linux-ad-gpo-usb.rules

# Neutral Polkit NetworkManager rule (blocks disconnect/Wi-Fi/settings changes from tray & nmcli)
cat > /etc/polkit-1/rules.d/49-linux-ad-gpo-network.rules << 'EOF_POLKIT_NET'
// linux-ad-gpo Contract v1 — neutral per-user NetworkManager control policy
polkit.addRule(function(action, subject) {
    if (action.id === "org.freedesktop.NetworkManager.network-control" ||
        action.id.indexOf("org.freedesktop.NetworkManager.enable-disable-") === 0 ||
        action.id.indexOf("org.freedesktop.NetworkManager.settings.modify.") === 0 ||
        action.id.indexOf("org.freedesktop.NetworkManager.wifi.share.") === 0) {
        if (!subject.user || subject.user === "root") {
            return polkit.Result.NOT_HANDLED;
        }
        try {
            polkit.spawn(["/usr/local/bin/linux-ad-gpo-check-network", subject.user]);
            return polkit.Result.NOT_HANDLED;
        } catch (e) {
            return polkit.Result.NO;
        }
    }
    return polkit.Result.NOT_HANDLED;
});
EOF_POLKIT_NET
chmod 0644 /etc/polkit-1/rules.d/49-linux-ad-gpo-network.rules

# 8. Fast PAM login hook (applies Kiosk & guards before desktop starts; DM-agnostic: SDDM, plasmalogin, GDM)
cat > /etc/pam.d/linux-ad-gpo << 'EOF_PAM_GPO'
session optional pam_exec.so quiet /usr/local/bin/linux-ad-gpo-sync --pam
EOF_PAM_GPO

for _dm_pam in sddm plasmalogin gdm-password; do
    if [ ! -f "/etc/pam.d/${_dm_pam}" ] && [ -f "/usr/lib/pam.d/${_dm_pam}" ]; then
        cp "/usr/lib/pam.d/${_dm_pam}" "/etc/pam.d/${_dm_pam}"
    fi
    if [ -f "/etc/pam.d/${_dm_pam}" ] && ! grep -q "linux-ad-gpo" "/etc/pam.d/${_dm_pam}"; then
        printf '\nsession optional pam_exec.so quiet /usr/local/bin/linux-ad-gpo-sync --pam\n' >> "/etc/pam.d/${_dm_pam}"
    fi
done

# 9. Autostart logon script runner (runs /run/linux-ad-gpo/xdg/$USER/logon-scripts/*)
cat > /usr/local/bin/linux-ad-gpo-logon-runner << 'EOF_LOGON'
#!/usr/bin/env bash
_USER="${USER:-$(id -un)}"
_SDIR="/run/linux-ad-gpo/xdg/${_USER}/logon-scripts"
[ -d "$_SDIR" ] || exit 0
for _s in "$_SDIR"/*; do
    [ -x "$_s" ] || continue
    "$_s" >/dev/null 2>&1 &
done
EOF_LOGON
chmod 0755 /usr/local/bin/linux-ad-gpo-logon-runner

install -d -m 0755 /etc/xdg/autostart
cat > /etc/xdg/autostart/linux-ad-gpo-logon.desktop << 'EOF_AUTOS'
[Desktop Entry]
Type=Application
Name=linux-ad-gpo Logon Scripts
Exec=/usr/local/bin/linux-ad-gpo-logon-runner
X-KDE-autostart-phase=2
NoDisplay=true
EOF_AUTOS

# 10. Systemd units (periodic 30s sync + idle background Flatpak worker)
cat > /etc/systemd/system/linux-ad-gpo-sync.service << 'EOF_SYNC_SVC'
[Unit]
Description=linux-ad-gpo Workstation Policy Sync
After=network-online.target sssd.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/linux-ad-gpo-sync
TimeoutStartSec=90
EOF_SYNC_SVC

cat > /etc/systemd/system/linux-ad-gpo-sync.timer << 'EOF_SYNC_TMR'
[Unit]
Description=Run linux-ad-gpo Workstation Policy Sync every 30s

[Timer]
OnBootSec=10s
OnUnitActiveSec=30s
AccuracySec=5s
Unit=linux-ad-gpo-sync.service

[Install]
WantedBy=timers.target
EOF_SYNC_TMR

cat > /etc/systemd/system/linux-ad-gpo-flatpak.service << 'EOF_FP_SVC'
[Unit]
Description=linux-ad-gpo Declarative Flatpak Worker
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Nice=19
IOSchedulingClass=idle
ExecStart=/usr/local/bin/linux-ad-gpo-sync --flatpak
TimeoutStartSec=3600
EOF_FP_SVC

systemctl daemon-reload
systemctl enable --now linux-ad-gpo-sync.timer

# Preserve distro Kerberos drop-ins (e.g. Fedora /etc/krb5.conf.d/kcm_default_ccache for SELinux cifs.upcall)
if [ -d /etc/krb5.conf.d ] && [ -f /etc/krb5.conf ] && ! grep -qE '^[[:space:]]*includedir[[:space:]]+/etc/krb5\.conf\.d/?' /etc/krb5.conf; then
    _krb_tmp=$(mktemp /etc/krb5.conf.gpo.XXXXXX)
    { printf 'includedir /etc/krb5.conf.d/\n\n'; cat /etc/krb5.conf; } > "$_krb_tmp"
    chmod 0644 "$_krb_tmp"
    mv -f "$_krb_tmp" /etc/krb5.conf
    gpo_selinux_relabel /etc/krb5.conf
    systemctl enable --now sssd-kcm.socket 2>/dev/null || true
fi

gpo_selinux_relabel \
    /usr/local/lib/linux-ad-gpo \
    /usr/local/bin/linux-ad-gpo-sync \
    /usr/local/bin/linux-ad-gpo-merge-firefox \
    /usr/local/bin/linux-ad-gpo-check-usb \
    /usr/local/bin/linux-ad-gpo-check-network \
    /usr/local/bin/linux-ad-gpo-logon-runner \
    /usr/local/bin/konsole \
    /usr/local/bin/plasma-discover \
    /usr/local/bin/systemsettings \
    /usr/local/bin/gnome-control-center \
    /usr/local/bin/gnome-software \
    /usr/local/bin/kgx \
    /usr/local/bin/gnome-terminal \
    /usr/local/bin/ptyxis \
    /etc/linux-ad-gpo \
    /etc/systemd/user-environment-generators/90-linux-ad-gpo-xdg \
    /etc/polkit-1/rules.d/49-linux-ad-gpo-usb.rules \
    /etc/polkit-1/rules.d/49-linux-ad-gpo-network.rules \
    /etc/pam.d/sddm \
    /etc/pam.d/plasmalogin \
    /etc/pam.d/gdm-password \
    /etc/pam.d/linux-ad-gpo

/usr/local/bin/linux-ad-gpo-sync --sddm-hw >/dev/null 2>&1 || true
systemctl start --no-block linux-ad-gpo-sync.service >/dev/null 2>&1 || true

echo "[$_GPO_H] ✔ linux-ad-gpo agent & all 5 Contract v1 hooks installed."
EOF_AGENT_BODY
}
