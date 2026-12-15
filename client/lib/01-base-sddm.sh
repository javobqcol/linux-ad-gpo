#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Neutral multi-distro KDE Plasma 6 workstation baseline & SDDM theme (Arch, Fedora, Debian/Kubuntu, openSUSE).

payload_base_sddm() {
    local scheme="https"
    [ "${GPO_API_TLS:-1}" = "0" ] && scheme="http"
    local health_url="${scheme}://${SERVER_IP}:${GPO_API_PORT:-8760}/api/v1/health"

    cat << EOF_BASE_VARS
ORG_NAME="${ORG_NAME:-Example Organization}"
DOMAIN="${DOMAIN}"
OVERRIDE_REGIONAL="${OVERRIDE_REGIONAL:-0}"
TIMEZONE="${TIMEZONE:-}"
LOCALE="${LOCALE:-}"
KEYMAP_CONSOLE="${KEYMAP_CONSOLE:-}"
KEYMAP_X11="${KEYMAP_X11:-}"
PACMAN_CACHE_URL="${PACMAN_CACHE_URL:-}"
GPO_HEALTH_URL="${health_url}"
SDDM_THEME_STYLE="${SDDM_THEME_STYLE:-dark}"
EOF_BASE_VARS

    cat << 'EOF_BASE_BODY'
set -euo pipefail

# Detect desktop environment / display manager before touching DM packages (R-24)
_has_plasma=0
if command -v plasmashell >/dev/null 2>&1 || [ -f /usr/share/wayland-sessions/plasma.desktop ] || [ -f /usr/share/xsessions/plasma.desktop ]; then
    _has_plasma=1
fi
_has_gdm=0
for _gdm_svc in gdm.service gdm3.service; do
    if systemctl is-active --quiet "$_gdm_svc" 2>/dev/null || systemctl is-enabled --quiet "$_gdm_svc" 2>/dev/null; then
        _has_gdm=1
        break
    fi
done
if [ "$_has_gdm" = "0" ] && [ -L /etc/systemd/system/display-manager.service ]; then
    case "$(readlink -f /etc/systemd/system/display-manager.service 2>/dev/null || true)" in
        */gdm.service|*/gdm3.service) _has_gdm=1 ;;
    esac
fi
_use_sddm=1
if [ "$_has_gdm" = "1" ] && [ "$_has_plasma" = "0" ]; then
    _use_sddm=0
fi

echo "[$_GPO_H] ── Applying workstation baseline ($([ "$_use_sddm" = "1" ] && echo "KDE Plasma 6 / SDDM" || echo "GNOME / GDM preserved")) ──"

# 1. Optional Arch Linux local Pacman cache mirror
if [ "$GPO_PKG_MGR" = "pacman" ] && [ -n "$PACMAN_CACHE_URL" ] && [ -f /etc/pacman.d/mirrorlist ]; then
    if ! grep -qF "$PACMAN_CACHE_URL" /etc/pacman.d/mirrorlist; then
        sed -i "1i Server = ${PACMAN_CACHE_URL}" /etc/pacman.d/mirrorlist
        echo "[$_GPO_H] Prepended local Pacman cache mirror."
    fi
fi

# 2. Time sync (NTP for Kerberos) & optional regional override (R-24: preserve workstation locale/tz/keymap by default)
if command -v timedatectl >/dev/null 2>&1; then
    timedatectl set-ntp true 2>/dev/null || true
fi

_valid_regional() {
    local v="${1:-}"
    case "$v" in
        ""|"(unset)"|"n/a"|"N/A"|"none"|"None") return 1 ;;
    esac
    [[ "$v" =~ ^[A-Za-z0-9._/@+-]+$ ]]
}

if [ "${OVERRIDE_REGIONAL:-0}" = "1" ]; then
    if _valid_regional "$TIMEZONE" && [ -f "/usr/share/zoneinfo/${TIMEZONE}" ] && command -v timedatectl >/dev/null 2>&1; then
        timedatectl set-timezone "$TIMEZONE" 2>/dev/null || true
    fi
    if _valid_regional "$LOCALE"; then
        if [ -f /etc/locale.gen ]; then
            sed -i -E "s/^#[[:space:]]*(${LOCALE}[[:space:]]+UTF-8)/\1/" /etc/locale.gen
            locale-gen >/dev/null 2>&1 || true
        fi
        printf 'LANG=%s\n' "$LOCALE" > /etc/locale.conf
    fi
    if _valid_regional "$KEYMAP_CONSOLE"; then
        printf 'KEYMAP=%s\n' "$KEYMAP_CONSOLE" > /etc/vconsole.conf
    fi
    if _valid_regional "$KEYMAP_X11"; then
        mkdir -p /etc/X11/xorg.conf.d
        cat > /etc/X11/xorg.conf.d/00-keyboard.conf << EOF_KB
Section "InputClass"
    Identifier "system-keyboard"
    MatchIsKeyboard "on"
    Option "XkbLayout" "${KEYMAP_X11}"
EndSection
EOF_KB
    fi
    echo "[$_GPO_H] Applied explicit regional override (OVERRIDE_REGIONAL=1)."
else
    # Self-heal legacy pre-R-24 poisoned X11 keyboard snippet (causes kwin_wayland libxkbcommon crash on keypress)
    if grep -q '(unset)' /etc/X11/xorg.conf.d/00-keyboard.conf 2>/dev/null; then
        rm -f /etc/X11/xorg.conf.d/00-keyboard.conf
        echo "[$_GPO_H] Removed legacy poisoned /etc/X11/xorg.conf.d/00-keyboard.conf ((unset))."
    fi
    echo "[$_GPO_H] Preserving existing workstation locale/timezone/keymap (NTP enabled)."
fi

# 3. Core workstation packages
if [ "$_use_sddm" = "1" ]; then
    gpo_pkg_install sddm avahi earlyoom ethtool zram flatpak
else
    gpo_pkg_install avahi earlyoom ethtool zram flatpak
fi

if command -v flatpak >/dev/null 2>&1; then
    flatpak remote-add --if-not-exists --system flathub https://dl.flathub.org/repo/flathub.flatpakrepo >/dev/null 2>&1 || true
fi

# 4. Avahi mDNS (for local LAN discovery / printers) + firewalld
systemctl enable --now avahi-daemon.service >/dev/null 2>&1 || true
gpo_configure_nss_mdns
if systemctl is-active --quiet firewalld.service 2>/dev/null && command -v firewall-cmd >/dev/null 2>&1; then
    firewall-cmd --permanent --add-service=ssh >/dev/null 2>&1 || true
    firewall-cmd --permanent --add-service=mdns >/dev/null 2>&1 || true
    firewall-cmd --reload >/dev/null 2>&1 || true
fi

# 5. Wake-on-LAN (wired NICs)
cat > /usr/local/bin/linux-ad-gpo-enable-wol << 'EOF_WOL_BIN'
#!/usr/bin/env bash
for dev_path in /sys/class/net/*; do
    [ -e "$dev_path" ] || continue
    dev=$(basename "$dev_path")
    [ "$dev" = "lo" ] && continue
    [ -d "$dev_path/wireless" ] && continue
    [ -e "$dev_path/device" ] || continue
    ethtool -s "$dev" wol g >/dev/null 2>&1 || true
done
EOF_WOL_BIN
chmod 0755 /usr/local/bin/linux-ad-gpo-enable-wol

cat > /etc/systemd/system/linux-ad-gpo-wol.service << 'EOF_WOL_SVC'
[Unit]
Description=Enable Wake-on-LAN on wired interfaces (linux-ad-gpo)
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/linux-ad-gpo-enable-wol

[Install]
WantedBy=multi-user.target
EOF_WOL_SVC
systemctl daemon-reload
systemctl enable --now linux-ad-gpo-wol.service >/dev/null 2>&1 || true

# 6. ZRAM (zstd) + desktop responsiveness sysctl + I/O schedulers
mkdir -p /etc/systemd
cat > /etc/systemd/zram-generator.conf << 'EOF_ZRAM'
[zram0]
zram-size = min(ram / 2, 4096)
compression-algorithm = zstd
swap-priority = 100
EOF_ZRAM

mkdir -p /etc/sysctl.d
cat > /etc/sysctl.d/99-linux-ad-gpo-perf.conf << 'EOF_SYSCTL'
vm.swappiness = 100
vm.vfs_cache_pressure = 50
vm.page-cluster = 0
EOF_SYSCTL
sysctl --system >/dev/null 2>&1 || true

mkdir -p /etc/udev/rules.d
cat > /etc/udev/rules.d/60-linux-ad-gpo-iosched.rules << 'EOF_UDEV'
ACTION=="add|change", KERNEL=="nvme[0-9]n[0-9]", ATTR{queue/scheduler}="none"
ACTION=="add|change", KERNEL=="sd[a-z]", ATTR{queue/rotational}=="0", ATTR{queue/scheduler}="mq-deadline"
ACTION=="add|change", KERNEL=="sd[a-z]", ATTR{queue/rotational}=="1", ATTR{queue/scheduler}="bfq"
EOF_UDEV

# 7. Journald cap, coredump disable, fast reboot/logout, earlyoom
mkdir -p /etc/systemd/journald.conf.d /etc/systemd/coredump.conf.d /etc/systemd/system.conf.d /etc/systemd/logind.conf.d
cat > /etc/systemd/journald.conf.d/50-linux-ad-gpo.conf << 'EOF_JRN'
[Journal]
SystemMaxUse=50M
RuntimeMaxUse=25M
EOF_JRN
cat > /etc/systemd/coredump.conf.d/50-linux-ad-gpo.conf << 'EOF_CORE'
[Coredump]
Storage=none
ProcessSizeMax=0
EOF_CORE
cat > /etc/systemd/system.conf.d/50-linux-ad-gpo-faststop.conf << 'EOF_FAST'
[Manager]
DefaultTimeoutStopSec=10s
EOF_FAST
cat > /etc/systemd/logind.conf.d/50-linux-ad-gpo.conf << 'EOF_LOGIND'
[Login]
KillUserProcesses=yes
EOF_LOGIND
systemctl enable --now earlyoom.service >/dev/null 2>&1 || true

# 8. Disable KWallet prompt friction + browser keyring prompts for AD roaming logins
mkdir -p /etc/xdg
cat > /etc/xdg/kwalletrc << 'EOF_KWALLET'
[Wallet]
Enabled=false
First Use=false
EOF_KWALLET
for fdir in /etc/chromium /etc/opt/chrome; do
    mkdir -p "$fdir"
done
printf '%s\n' '--password-store=basic' > /etc/chromium-flags.conf

# 9. Neutral SDDM Qt6 QML greeter theme (skipped on pure GNOME/GDM workstations without Plasma, R-24)
if [ "$_use_sddm" = "1" ]; then
THEME_DIR="/usr/share/sddm/themes/linux-ad-gpo"
ICONS_DIR="${THEME_DIR}/icons"
mkdir -p "$THEME_DIR" "$ICONS_DIR" /usr/local/share/backgrounds /etc/sddm.conf.d /var/lib/sddm

cat > "$ICONS_DIR/server-ok.svg" << 'EOF_IC1'
<svg xmlns="http://www.w3.org/2000/svg" width="28" height="20" viewBox="0 0 28 20" fill="none" stroke="#22c55e" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
  <rect x="1.5" y="3" width="8" height="13" rx="1.5"/>
  <line x1="4" y1="6.5" x2="7" y2="6.5"/>
  <line x1="4" y1="9.5" x2="7" y2="9.5"/>
  <circle cx="5.5" cy="13" r="0.8" fill="#22c55e"/>
  <path d="M9.5 10 H17"/>
  <rect x="17" y="4.5" width="9.5" height="7.5" rx="1.2"/>
  <line x1="20" y1="15" x2="23.5" y2="15"/>
  <line x1="21.75" y1="12" x2="21.75" y2="15"/>
</svg>
EOF_IC1

cat > "$ICONS_DIR/server-cut.svg" << 'EOF_IC2'
<svg xmlns="http://www.w3.org/2000/svg" width="28" height="20" viewBox="0 0 28 20" fill="none" stroke="#f59e0b" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
  <rect x="1.5" y="3" width="8" height="13" rx="1.5"/>
  <line x1="4" y1="6.5" x2="7" y2="6.5"/>
  <line x1="4" y1="9.5" x2="7" y2="9.5"/>
  <path d="M9.5 10 H11.5"/>
  <path d="M15 10 H17"/>
  <path d="M12 7.5 L14.5 12.5 M14.5 7.5 L12 12.5" stroke="#ef4444" stroke-width="2"/>
  <rect x="17" y="4.5" width="9.5" height="7.5" rx="1.2"/>
  <line x1="20" y1="15" x2="23.5" y2="15"/>
  <line x1="21.75" y1="12" x2="21.75" y2="15"/>
</svg>
EOF_IC2

cat > "$ICONS_DIR/net-eth.svg" << 'EOF_IC3'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
  <rect x="4" y="3" width="16" height="12" rx="2"/>
  <path d="M8 7v3M12 7v3M16 7v3"/>
  <path d="M12 15v6M8 21h8"/>
</svg>
EOF_IC3

cat > "$ICONS_DIR/net-wifi.svg" << 'EOF_IC4'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M2.5 9.5a14 14 0 0 1 19 0"/>
  <path d="M6 13a9 9 0 0 1 12 0"/>
  <path d="M9.5 16.5a4.5 4.5 0 0 1 5 0"/>
  <circle cx="12" cy="19.5" r="1.2" fill="#38bdf8"/>
</svg>
EOF_IC4

cat > "$ICONS_DIR/net-offline.svg" << 'EOF_IC5'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#ef4444" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
  <circle cx="12" cy="12" r="9"/>
  <path d="M3.6 9h16.8M3.6 15h16.8"/>
  <ellipse cx="12" cy="12" rx="4" ry="9"/>
  <line x1="3" y1="3" x2="21" y2="21" stroke="#f87171" stroke-width="2.2"/>
</svg>
EOF_IC5

cat > "$ICONS_DIR/avatar-dark.svg" << 'EOF_IC6'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#93c5fd" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
  <circle cx="12" cy="8" r="4"/>
  <path d="M4 20c0-3.5 3.6-6 8-6s8 2.5 8 6"/>
</svg>
EOF_IC6

cat > "$ICONS_DIR/avatar-light.svg" << 'EOF_IC7'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
  <circle cx="12" cy="8" r="4"/>
  <path d="M4 20c0-3.5 3.6-6 8-6s8 2.5 8 6"/>
</svg>
EOF_IC7

cat > "$ICONS_DIR/reboot-dark.svg" << 'EOF_IC8'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#e2e8f0" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M21 12a9 9 0 1 1-2.64-6.36"/>
  <polyline points="21 3 21 9 15 9"/>
</svg>
EOF_IC8

cat > "$ICONS_DIR/reboot-light.svg" << 'EOF_IC9'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#1e293b" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M21 12a9 9 0 1 1-2.64-6.36"/>
  <polyline points="21 3 21 9 15 9"/>
</svg>
EOF_IC9

cat > "$ICONS_DIR/power.svg" << 'EOF_IC10'
<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#ef4444" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M12 2v10"/>
  <path d="M18.36 6.64a9 9 0 1 1-12.73 0"/>
</svg>
EOF_IC10

cat > "$ICONS_DIR/eye-dark.svg" << 'EOF_IC11'
<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/>
  <circle cx="12" cy="12" r="3"/>
</svg>
EOF_IC11

cat > "$ICONS_DIR/eye-off-dark.svg" << 'EOF_IC12'
<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-7 0-11-7-11-7a21.8 21.8 0 0 1 5.06-5.94"/>
  <path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c7 0 11 7 11 7a21.8 21.8 0 0 1-3.17 4.26"/>
  <path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/>
  <line x1="1" y1="1" x2="23" y2="23"/>
</svg>
EOF_IC12

cat > "$ICONS_DIR/eye-light.svg" << 'EOF_IC13'
<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#64748b" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/>
  <circle cx="12" cy="12" r="3"/>
</svg>
EOF_IC13

cat > "$ICONS_DIR/eye-off-light.svg" << 'EOF_IC14'
<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#64748b" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
  <path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-7 0-11-7-11-7a21.8 21.8 0 0 1 5.06-5.94"/>
  <path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c7 0 11 7 11 7a21.8 21.8 0 0 1-3.17 4.26"/>
  <path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/>
  <line x1="1" y1="1" x2="23" y2="23"/>
</svg>
EOF_IC14

cat > "$THEME_DIR/metadata.desktop" << 'EOF_META'
[SddmGreeterTheme]
Name=linux-ad-gpo
Description=Clean enterprise Active Directory login theme for KDE Plasma 6
Author=linux-ad-gpo
License=GPL-3.0-or-later
Type=sddm-theme
Version=2.1
MainScript=Main.qml
ConfigFile=theme.conf
QtVersion=6
EOF_META

cat > "$THEME_DIR/theme.conf" << EOF_TCONF
[General]
orgName=${ORG_NAME}
domainName=${DOMAIN}
healthUrl=${GPO_HEALTH_URL}
themeStyle=${SDDM_THEME_STYLE}
background=/usr/local/share/backgrounds/sddm-login.jpg
EOF_TCONF

cat > "$THEME_DIR/Main.qml" << 'EOF_QML'
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root
    width: 1280
    height: 720
    color: isLight ? "#f1f5f9" : "#0f172a"

    property string orgName: config.orgName || "Enterprise Linux"
    property string domainName: config.domainName || ""
    property string healthUrl: config.healthUrl || ""
    property string apiBaseUrl: healthUrl ? healthUrl.replace(/\/api\/v1\/health\/?$/, "") : ""
    property string themeStyle: (config.themeStyle || "dark").toLowerCase()
    property string bgFillModeName: (config.backgroundFillMode || "fill").toLowerCase()
    property bool isLight: themeStyle === "light"
    property bool isSplit: themeStyle === "split"

    property bool serverOnline: false
    property string netType: "ethernet"
    property bool hasBattery: false
    property int batteryPct: 100
    property bool batteryCharging: false
    property string statusMsg: ""
    property bool statusOk: false
    property string pamMsg: ""
    property bool changeMode: false
    property bool busy: false
    property string pendingUser: ""
    property string pendingCurrentPass: ""
    property string policyHint: ""
    property int currentSessionIndex: sessionModel ? Math.max(0, sessionModel.lastIndex) : 0

    property color pillBg: isLight ? "#d9ffffff" : "#b80f172a"
    property color pillBorder: isLight ? "#260f172a" : "#4094a3b8"
    property color pillFg: isLight ? "#0f172a" : "#f1f5f9"
    property color pillMuted: isLight ? "#475569" : "#94a3b8"
    property color cardBg: isLight ? "#e0ffffff" : (isSplit ? "#e60f172a" : "#d90f172a")
    property color cardBorder: isLight ? "#260f172a" : "#4094a3b8"
    property color cardFg: isLight ? "#0f172a" : "#f8fafc"
    property color inputBg: isLight ? "#f8fafc" : "#1e293b"
    property color inputBorder: isLight ? "#cbd5e1" : "#334155"
    property color inputFg: isLight ? "#0f172a" : "#f8fafc"
    property color placeholderFg: isLight ? "#64748b" : "#94a3b8"

    Image {
        id: bgImage
        anchors.fill: parent
        source: config.background ? ("file://" + config.background) : ""
        fillMode: root.bgFillModeName === "fit" ? Image.PreserveAspectFit
                  : (root.bgFillModeName === "center" ? Image.Pad
                     : (root.bgFillModeName === "stretch" ? Image.Stretch
                        : Image.PreserveAspectCrop))
        visible: status === Image.Ready
    }

    Rectangle {
        anchors.fill: parent
        visible: !bgImage.visible
        gradient: Gradient {
            GradientStop { position: 0.0; color: isLight ? "#ffffff" : "#0f172a" }
            GradientStop { position: 1.0; color: isLight ? "#dbeafe" : "#1e293b" }
        }
    }

    Timer {
        interval: 12000
        running: healthUrl.length > 0
        repeat: true
        triggeredOnStart: true
        onTriggered: {
            var xhr = new XMLHttpRequest();
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE) {
                    root.serverOnline = (xhr.status >= 200 && xhr.status < 300);
                }
            };
            xhr.open("GET", healthUrl, true);
            xhr.send();
        }
    }

    Timer {
        interval: 10000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: {
            var xhr = new XMLHttpRequest();
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE && xhr.responseText) {
                    try {
                        var hw = JSON.parse(xhr.responseText);
                        if (hw.net_type) root.netType = hw.net_type;
                        root.hasBattery = Boolean(hw.has_battery);
                        if (hw.battery_pct !== undefined) root.batteryPct = Number(hw.battery_pct);
                        root.batteryCharging = Boolean(hw.battery_charging);
                    } catch (e) {}
                }
            };
            xhr.open("GET", "file:///run/linux-ad-gpo/sddm-hw.json", true);
            xhr.send();
        }
    }

    Timer {
        interval: 1000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: clockText.text = Qt.formatDateTime(new Date(), "HH:mm  •  ddd dd MMM")
    }

    // Top-left status pill (Domain server-cable + Network + Laptop Battery)
    Rectangle {
        id: leftPill
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.margins: 22
        z: 10
        radius: 18
        height: 36
        width: leftRow.implicitWidth + 24
        color: root.pillBg
        border.color: root.pillBorder
        border.width: 1

        RowLayout {
            id: leftRow
            anchors.centerIn: parent
            spacing: 10

            // Domain AD server-cable connectivity icon
            Item {
                width: 26
                height: 20
                Image {
                    anchors.centerIn: parent
                    source: root.serverOnline ? "icons/server-ok.svg" : "icons/server-cut.svg"
                    sourceSize.width: 26
                    sourceSize.height: 19
                    smooth: true
                }
                HoverHandler { id: hDomain }
                ToolTip.visible: hDomain.hovered
                ToolTip.delay: 150
                ToolTip.text: root.domainName + (root.serverOnline ? " · Connected" : " · Offline (cached mode)")
            }

            Rectangle { width: 1; height: 14; color: root.pillBorder }

            // Local network icon (Ethernet / Wi-Fi / Offline Globe)
            Item {
                width: 20
                height: 20
                Image {
                    anchors.centerIn: parent
                    source: root.netType === "offline"
                            ? "icons/net-offline.svg"
                            : (root.netType === "wifi" ? "icons/net-wifi.svg" : "icons/net-eth.svg")
                    sourceSize.width: 18
                    sourceSize.height: 18
                    smooth: true
                }
                HoverHandler { id: hNet }
                ToolTip.visible: hNet.hovered
                ToolTip.delay: 150
                ToolTip.text: root.netType === "offline"
                              ? "No network connection"
                              : (root.netType === "wifi" ? "Wi-Fi connected" : "Wired network (Ethernet)")
            }

            // Battery indicator (laptops only)
            Rectangle { visible: root.hasBattery; width: 1; height: 14; color: root.pillBorder }

            Item {
                visible: root.hasBattery
                width: batRow.implicitWidth
                height: 20

                RowLayout {
                    id: batRow
                    anchors.centerIn: parent
                    spacing: 5

                    Item {
                        width: 24
                        height: 14
                        Rectangle {
                            x: 0; y: 1; width: 20; height: 12; radius: 2.5
                            color: "transparent"
                            border.color: root.pillFg
                            border.width: 1.4
                            Rectangle {
                                x: 2; y: 2; height: 8; radius: 1.2
                                width: Math.max(2, Math.round((Math.max(0, Math.min(100, root.batteryPct)) / 100.0) * 16))
                                color: root.batteryCharging ? "#38bdf8" : (root.batteryPct > 25 ? "#22c55e" : "#ef4444")
                            }
                        }
                        Rectangle {
                            x: 21; y: 4; width: 2.5; height: 6; radius: 1
                            color: root.pillFg
                        }
                    }

                    Label {
                        text: root.batteryPct + "%" + (root.batteryCharging ? " ⚡" : "")
                        color: root.pillFg
                        font.pixelSize: 12
                        font.weight: Font.Medium
                    }
                }
                HoverHandler { id: hBat }
                ToolTip.visible: hBat.hovered
                ToolTip.delay: 150
                ToolTip.text: "Battery: " + root.batteryPct + "%" + (root.batteryCharging ? " · Charging" : " · On battery")
            }
        }
    }

    // Top-right pill: Clock + Workstation Hostname stacked in the same clean subtle font
    Rectangle {
        id: rightPill
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.margins: 22
        z: 10
        radius: 12
        width: rightCol.implicitWidth + 24
        height: rightCol.implicitHeight + 14
        color: root.pillBg
        border.color: root.pillBorder
        border.width: 1

        ColumnLayout {
            id: rightCol
            anchors.centerIn: parent
            spacing: 2

            Label {
                id: clockText
                color: root.pillFg
                font.pixelSize: 13
                font.weight: Font.Medium
                Layout.alignment: Qt.AlignRight
            }

            Label {
                id: hostText
                text: (sddm.hostName || "").toUpperCase()
                color: root.pillMuted
                font.pixelSize: 13
                font.weight: Font.Normal
                Layout.alignment: Qt.AlignRight
            }
        }
    }

    // Main login container (centered card for dark/light, full-height left sidebar for split)
    Rectangle {
        id: loginCard
        width: 390
        height: root.isSplit ? parent.height : (cardCol.implicitHeight + 56)
        anchors.verticalCenter: parent.verticalCenter
        anchors.horizontalCenter: root.isSplit ? undefined : parent.horizontalCenter
        anchors.left: root.isSplit ? parent.left : undefined
        radius: root.isSplit ? 0 : 16
        color: root.cardBg
        border.color: root.cardBorder
        border.width: 1

        ColumnLayout {
            id: cardCol
            anchors.verticalCenter: parent.verticalCenter
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.margins: 30
            spacing: 13

            Rectangle {
                width: 52
                height: 52
                radius: 26
                Layout.alignment: Qt.AlignHCenter
                color: root.isLight ? "#1f2563eb" : "#293b82f6"
                border.color: root.isLight ? "#592563eb" : "#6660a5fa"
                border.width: 1

                Image {
                    anchors.centerIn: parent
                    source: root.isLight ? "icons/avatar-light.svg" : "icons/avatar-dark.svg"
                    sourceSize.width: 26
                    sourceSize.height: 26
                    smooth: true
                }
            }

            Label {
                text: root.orgName
                color: root.cardFg
                font.pixelSize: 22
                font.weight: Font.DemiBold
                Layout.alignment: Qt.AlignHCenter
            }

            Label {
                text: root.domainName
                color: root.pillMuted
                font.pixelSize: 13
                Layout.alignment: Qt.AlignHCenter
            }

            TextField {
                id: userInput
                visible: !root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                Layout.topMargin: 6
                placeholderText: "Username"
                placeholderTextColor: root.placeholderFg
                focus: true
                color: root.inputFg
                font.pixelSize: 14
                leftPadding: 12
                rightPadding: 12
                topPadding: 10
                bottomPadding: 10
                background: Rectangle {
                    radius: 8
                    color: root.inputBg
                    border.color: userInput.activeFocus ? "#3b82f6" : root.inputBorder
                    border.width: userInput.activeFocus ? 1.5 : 1
                }
                onAccepted: passInput.forceActiveFocus()
            }

            TextField {
                id: passInput
                property bool showPass: false
                visible: !root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                placeholderText: "Password"
                placeholderTextColor: root.placeholderFg
                echoMode: showPass ? TextInput.Normal : TextInput.Password
                color: root.inputFg
                font.pixelSize: 14
                leftPadding: 12
                rightPadding: 38
                topPadding: 10
                bottomPadding: 10
                background: Rectangle {
                    radius: 8
                    color: root.inputBg
                    border.color: passInput.activeFocus ? "#3b82f6" : root.inputBorder
                    border.width: passInput.activeFocus ? 1.5 : 1
                }
                Item {
                    anchors.right: parent.right
                    anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                    width: 28
                    height: 28
                    Image {
                        anchors.centerIn: parent
                        source: root.isLight
                                ? (passInput.showPass ? "icons/eye-off-light.svg" : "icons/eye-light.svg")
                                : (passInput.showPass ? "icons/eye-off-dark.svg" : "icons/eye-dark.svg")
                        sourceSize.width: 18
                        sourceSize.height: 18
                        smooth: true
                    }
                    HoverHandler { id: hEyePass }
                    ToolTip.visible: hEyePass.hovered
                    ToolTip.delay: 200
                    ToolTip.text: passInput.showPass ? "Hide password" : "Show password"
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                            passInput.showPass = !passInput.showPass;
                            passInput.forceActiveFocus();
                        }
                    }
                }
                onAccepted: doLogin()
            }

            Button {
                visible: !root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                Layout.topMargin: 4
                height: 40
                text: root.busy ? "Signing In..." : "Sign In"
                onClicked: doLogin()
                background: Rectangle {
                    radius: 8
                    color: parent.down ? "#1d4ed8" : (parent.hovered ? "#3b82f6" : "#2563eb")
                }
                contentItem: Label {
                    text: parent.text
                    color: "#ffffff"
                    font.pixelSize: 14
                    font.weight: Font.Medium
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
            }

            Label {
                visible: root.changeMode
                text: "Password change required for " + root.pendingUser
                color: root.cardFg
                font.pixelSize: 13
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                Layout.topMargin: 4
                horizontalAlignment: Text.AlignHCenter
            }

            Label {
                visible: root.changeMode && root.policyHint.length > 0
                text: root.policyHint
                color: root.pillMuted
                font.pixelSize: 11
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
            }

            TextField {
                id: newPassInput
                property bool showPass: false
                visible: root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                placeholderText: "New password"
                placeholderTextColor: root.placeholderFg
                echoMode: showPass ? TextInput.Normal : TextInput.Password
                color: root.inputFg
                font.pixelSize: 14
                leftPadding: 12
                rightPadding: 38
                topPadding: 10
                bottomPadding: 10
                background: Rectangle {
                    radius: 8
                    color: root.inputBg
                    border.color: newPassInput.activeFocus ? "#3b82f6" : root.inputBorder
                    border.width: newPassInput.activeFocus ? 1.5 : 1
                }
                Item {
                    anchors.right: parent.right
                    anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                    width: 28
                    height: 28
                    Image {
                        anchors.centerIn: parent
                        source: root.isLight
                                ? (newPassInput.showPass ? "icons/eye-off-light.svg" : "icons/eye-light.svg")
                                : (newPassInput.showPass ? "icons/eye-off-dark.svg" : "icons/eye-dark.svg")
                        sourceSize.width: 18
                        sourceSize.height: 18
                        smooth: true
                    }
                    HoverHandler { id: hEyeNewPass }
                    ToolTip.visible: hEyeNewPass.hovered
                    ToolTip.delay: 200
                    ToolTip.text: newPassInput.showPass ? "Hide password" : "Show password"
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                            newPassInput.showPass = !newPassInput.showPass;
                            newPassInput.forceActiveFocus();
                        }
                    }
                }
                onAccepted: confirmPassInput.forceActiveFocus()
            }

            TextField {
                id: confirmPassInput
                property bool showPass: false
                visible: root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                placeholderText: "Confirm new password"
                placeholderTextColor: root.placeholderFg
                echoMode: showPass ? TextInput.Normal : TextInput.Password
                color: root.inputFg
                font.pixelSize: 14
                leftPadding: 12
                rightPadding: 38
                topPadding: 10
                bottomPadding: 10
                background: Rectangle {
                    radius: 8
                    color: root.inputBg
                    border.color: confirmPassInput.activeFocus ? "#3b82f6" : root.inputBorder
                    border.width: confirmPassInput.activeFocus ? 1.5 : 1
                }
                Item {
                    anchors.right: parent.right
                    anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                    width: 28
                    height: 28
                    Image {
                        anchors.centerIn: parent
                        source: root.isLight
                                ? (confirmPassInput.showPass ? "icons/eye-off-light.svg" : "icons/eye-light.svg")
                                : (confirmPassInput.showPass ? "icons/eye-off-dark.svg" : "icons/eye-dark.svg")
                        sourceSize.width: 18
                        sourceSize.height: 18
                        smooth: true
                    }
                    HoverHandler { id: hEyeConfirmPass }
                    ToolTip.visible: hEyeConfirmPass.hovered
                    ToolTip.delay: 200
                    ToolTip.text: confirmPassInput.showPass ? "Hide password" : "Show password"
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                            confirmPassInput.showPass = !confirmPassInput.showPass;
                            confirmPassInput.forceActiveFocus();
                        }
                    }
                }
                onAccepted: doPasswordChange()
            }

            Button {
                visible: root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                Layout.topMargin: 4
                height: 40
                text: root.busy ? "Updating..." : "Change Password & Sign In"
                onClicked: doPasswordChange()
                background: Rectangle {
                    radius: 8
                    color: parent.down ? "#1d4ed8" : (parent.hovered ? "#3b82f6" : "#2563eb")
                }
                contentItem: Label {
                    text: parent.text
                    color: "#ffffff"
                    font.pixelSize: 14
                    font.weight: Font.Medium
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
            }

            Button {
                visible: root.changeMode
                enabled: !root.busy
                Layout.fillWidth: true
                height: 34
                text: "Cancel"
                onClicked: cancelPasswordChange()
                background: Rectangle {
                    radius: 8
                    color: parent.hovered ? root.inputBorder : "transparent"
                    border.color: root.inputBorder
                    border.width: 1
                }
                contentItem: Label {
                    text: parent.text
                    color: root.cardFg
                    font.pixelSize: 13
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
            }

            Label {
                visible: root.statusMsg.length > 0
                text: root.statusMsg
                color: root.statusOk
                       ? (root.isLight ? "#15803d" : "#86efac")
                       : (root.isLight ? "#dc2626" : "#fca5a5")
                font.pixelSize: 12
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
            }
        }
    }

    // Bottom-right circular icon-only power controls with tooltips
    Row {
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        anchors.margins: 22
        spacing: 12
        z: 10

        Button {
            id: btnReboot
            visible: sddm.canReboot
            implicitWidth: 42
            implicitHeight: 42
            width: 42
            height: 42
            padding: 0
            onClicked: sddm.reboot()
            ToolTip.visible: hovered
            ToolTip.delay: 150
            ToolTip.text: "Reboot"
            background: Rectangle {
                radius: 21
                color: btnReboot.hovered ? "#403b82f6" : root.pillBg
                border.color: root.pillBorder
                border.width: 1
            }
            contentItem: Item {
                implicitWidth: 42
                implicitHeight: 42
                Image {
                    anchors.centerIn: parent
                    source: root.isLight ? "icons/reboot-light.svg" : "icons/reboot-dark.svg"
                    sourceSize.width: 18
                    sourceSize.height: 18
                    smooth: true
                }
            }
        }

        Button {
            id: btnPower
            visible: sddm.canPowerOff
            implicitWidth: 42
            implicitHeight: 42
            width: 42
            height: 42
            padding: 0
            onClicked: sddm.powerOff()
            ToolTip.visible: hovered
            ToolTip.delay: 150
            ToolTip.text: "Power Off"
            background: Rectangle {
                radius: 21
                color: btnPower.hovered ? "#40ef4444" : root.pillBg
                border.color: root.pillBorder
                border.width: 1
            }
            contentItem: Item {
                implicitWidth: 42
                implicitHeight: 42
                Image {
                    anchors.centerIn: parent
                    source: "icons/power.svg"
                    sourceSize.width: 18
                    sourceSize.height: 18
                    smooth: true
                }
            }
        }
    }

    property var activeXhr: null

    Timer {
        id: preflightTimeout
        interval: 4000
        repeat: false
        onTriggered: {
            if (root.activeXhr) {
                try { root.activeXhr.abort(); } catch (e) {}
                root.activeXhr = null;
            }
            if (root.busy && !root.changeMode) {
                root.busy = false;
                sddm.login(userInput.text.trim(), passInput.text, root.currentSessionIndex);
            }
        }
    }

    function cancelPasswordChange() {
        root.changeMode = false;
        root.busy = false;
        root.pendingUser = "";
        root.pendingCurrentPass = "";
        root.policyHint = "";
        root.statusMsg = "";
        root.statusOk = false;
        newPassInput.text = "";
        newPassInput.showPass = false;
        confirmPassInput.text = "";
        confirmPassInput.showPass = false;
        passInput.text = "";
        passInput.showPass = false;
        userInput.forceActiveFocus();
    }

    function doLogin() {
        var u = userInput.text.trim();
        var p = passInput.text;
        if (!u || !p || root.busy) return;
        root.pamMsg = "";
        root.statusMsg = "";
        root.statusOk = false;

        if (!root.serverOnline || !root.apiBaseUrl) {
            sddm.login(u, p, root.currentSessionIndex);
            return;
        }

        root.busy = true;
        var xhr = new XMLHttpRequest();
        root.activeXhr = xhr;
        preflightTimeout.restart();
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) return;
            preflightTimeout.stop();
            root.activeXhr = null;
            root.busy = false;
            if (xhr.status === 200 && xhr.responseText) {
                try {
                    var res = JSON.parse(xhr.responseText);
                    if (res.status === "password_change_required") {
                        root.pendingUser = u;
                        root.pendingCurrentPass = p;
                        var pol = res.policy || {};
                        var minLen = pol.min_length || 8;
                        root.policyHint = "Minimum " + minLen + " characters" + (pol.complexity === "on" ? " · Complexity required" : "");
                        newPassInput.text = "";
                        newPassInput.showPass = false;
                        confirmPassInput.text = "";
                        confirmPassInput.showPass = false;
                        passInput.showPass = false;
                        root.changeMode = true;
                        newPassInput.forceActiveFocus();
                        return;
                    }
                } catch (e) {}
            }
            sddm.login(u, p, root.currentSessionIndex);
        };
        xhr.open("POST", root.apiBaseUrl + "/api/v1/password/preflight", true);
        xhr.setRequestHeader("Content-Type", "application/json");
        xhr.send(JSON.stringify({ username: u, password: p }));
    }

    function doPasswordChange() {
        if (root.busy) return;
        var np = newPassInput.text;
        var cp = confirmPassInput.text;
        root.statusOk = false;
        if (!np || !cp) {
            root.statusMsg = "Please enter and confirm your new password.";
            return;
        }
        if (np !== cp) {
            root.statusMsg = "Passwords do not match.";
            confirmPassInput.text = "";
            confirmPassInput.forceActiveFocus();
            return;
        }
        if (np === root.pendingCurrentPass) {
            root.statusMsg = "New password must be different from the current password.";
            newPassInput.text = "";
            confirmPassInput.text = "";
            newPassInput.forceActiveFocus();
            return;
        }

        root.busy = true;
        root.statusMsg = "";
        var xhr = new XMLHttpRequest();
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) return;
            root.busy = false;
            var res = {};
            try { res = JSON.parse(xhr.responseText || "{}"); } catch (e) {}
            if (xhr.status === 200 && res.ok) {
                var loginUser = root.pendingUser;
                root.changeMode = false;
                root.pendingUser = "";
                root.pendingCurrentPass = "";
                root.policyHint = "";
                newPassInput.text = "";
                newPassInput.showPass = false;
                confirmPassInput.text = "";
                confirmPassInput.showPass = false;
                passInput.text = np;
                passInput.showPass = false;
                root.statusOk = true;
                root.statusMsg = "Password updated. Signing in...";
                sddm.login(loginUser, np, root.currentSessionIndex);
            } else {
                root.statusOk = false;
                root.statusMsg = res.error || "Could not update password. Check domain policy.";
                newPassInput.text = "";
                confirmPassInput.text = "";
                newPassInput.forceActiveFocus();
            }
        };
        xhr.open("POST", root.apiBaseUrl + "/api/v1/password/change", true);
        xhr.setRequestHeader("Content-Type", "application/json");
        xhr.send(JSON.stringify({
            username: root.pendingUser,
            current_password: root.pendingCurrentPass,
            new_password: np
        }));
    }

    Connections {
        target: sddm
        function onInformationMessage(message) {
            var msg = String(message || "").trim();
            if (!msg) return;
            root.pamMsg = msg;
            root.statusOk = false;
            if (/expired|new one required|chauthtok|must change/i.test(msg)) {
                root.statusMsg = msg + " — Press Ctrl+Alt+F3 (or SSH) to change your password, then return here.";
            } else {
                root.statusMsg = msg;
            }
        }
        function onLoginFailed() {
            root.busy = false;
            root.statusOk = false;
            if (!root.pamMsg) {
                root.statusMsg = "Authentication failed. Please check your credentials.";
            }
            passInput.text = "";
            passInput.showPass = false;
            passInput.forceActiveFocus();
        }
    }
}
EOF_QML

rm -f /etc/sddm.conf.d/10-linux-ad-gpo.conf
cat > /etc/sddm.conf.d/zz-linux-ad-gpo.conf << 'EOF_SDDM'
[General]
InputMethod=

[Autologin]
User=
Session=

[Theme]
Current=linux-ad-gpo

[Users]
HideUsers=root
RememberLastUser=false
EOF_SDDM

# Disable openSUSE YaST autologin if present in /etc/sysconfig/displaymanager
if [ -f /etc/sysconfig/displaymanager ]; then
    sed -i -E 's/^DISPLAYMANAGER_AUTOLOGIN=.*/DISPLAYMANAGER_AUTOLOGIN=""/' /etc/sysconfig/displaymanager
fi

# Prefer Plasma Wayland session if installed
if [ -f /usr/share/wayland-sessions/plasma.desktop ]; then
    cat > /var/lib/sddm/state.conf << 'EOF_SSTATE'
[Last]
Session=/usr/share/wayland-sessions/plasma.desktop
EOF_SSTATE
fi

# Switch display-manager.service cleanly to SDDM (handles Plasma 6.6+ plasmalogin.service on Arch/Fedora)
if systemctl list-unit-files plasmalogin.service >/dev/null 2>&1; then
    systemctl disable plasmalogin.service >/dev/null 2>&1 || true
fi
systemctl enable --force sddm.service >/dev/null 2>&1 || true
gpo_selinux_relabel /usr/share/sddm/themes/linux-ad-gpo /etc/sddm.conf.d /usr/local/bin/linux-ad-gpo-enable-wol

echo "[$_GPO_H] ✔ Workstation baseline & SDDM theme configured."
else
    # Pure GNOME/GDM host: apply official GDM AD login hygiene (hide local user list) via dconf
    if command -v dconf >/dev/null 2>&1; then
        mkdir -p /etc/dconf/profile /etc/dconf/db/gdm.d/locks
        if [ ! -f /etc/dconf/profile/gdm ]; then
            cat > /etc/dconf/profile/gdm << 'EOF_GDM_PROF'
user-db:user
system-db:gdm
file-db:/usr/share/gdm/greeter-dconf-defaults
EOF_GDM_PROF
        elif ! grep -q '^system-db:gdm$' /etc/dconf/profile/gdm; then
            printf 'system-db:gdm\n' >> /etc/dconf/profile/gdm
        fi
        cat > /etc/dconf/db/gdm.d/00-linux-ad-gpo << 'EOF_GDM_DB'
# Managed by linux-ad-gpo (AD login screen hygiene for GDM)
[org/gnome/login-screen]
disable-user-list=true
EOF_GDM_DB
        cat > /etc/dconf/db/gdm.d/locks/00-linux-ad-gpo << 'EOF_GDM_LOCK'
/org/gnome/login-screen/disable-user-list
EOF_GDM_LOCK
        dconf update >/dev/null 2>&1 || true
    fi
    gpo_selinux_relabel /usr/local/bin/linux-ad-gpo-enable-wol /etc/dconf
    echo "[$_GPO_H] ✔ Workstation baseline configured (GDM preserved with disable-user-list=true; SDDM skipped on GNOME-only host)."
fi
EOF_BASE_BODY
}
