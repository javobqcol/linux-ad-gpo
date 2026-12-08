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
TIMEZONE="${TIMEZONE:-UTC}"
LOCALE="${LOCALE:-en_US.UTF-8}"
KEYMAP_CONSOLE="${KEYMAP_CONSOLE:-us}"
KEYMAP_X11="${KEYMAP_X11:-us}"
PACMAN_CACHE_URL="${PACMAN_CACHE_URL:-}"
GPO_HEALTH_URL="${health_url}"
EOF_BASE_VARS

    cat << 'EOF_BASE_BODY'
set -euo pipefail

echo "[$_GPO_H] ── Applying workstation baseline (KDE Plasma 6 / SDDM) ──"

# 1. Optional Arch Linux local Pacman cache mirror
if [ "$GPO_PKG_MGR" = "pacman" ] && [ -n "$PACMAN_CACHE_URL" ] && [ -f /etc/pacman.d/mirrorlist ]; then
    if ! grep -qF "$PACMAN_CACHE_URL" /etc/pacman.d/mirrorlist; then
        sed -i "1i Server = ${PACMAN_CACHE_URL}" /etc/pacman.d/mirrorlist
        echo "[$_GPO_H] Prepended local Pacman cache mirror."
    fi
fi

# 2. Timezone, locale, and keyboard defaults
if command -v timedatectl >/dev/null 2>&1; then
    timedatectl set-timezone "$TIMEZONE" 2>/dev/null || true
    timedatectl set-ntp true 2>/dev/null || true
fi
if [ -f /etc/locale.gen ]; then
    sed -i -E "s/^#[[:space:]]*(${LOCALE}[[:space:]]+UTF-8)/\1/" /etc/locale.gen
    locale-gen >/dev/null 2>&1 || true
fi
printf 'LANG=%s\n' "$LOCALE" > /etc/locale.conf
printf 'KEYMAP=%s\n' "$KEYMAP_CONSOLE" > /etc/vconsole.conf
mkdir -p /etc/X11/xorg.conf.d
cat > /etc/X11/xorg.conf.d/00-keyboard.conf << EOF_KB
Section "InputClass"
    Identifier "system-keyboard"
    MatchIsKeyboard "on"
    Option "XkbLayout" "${KEYMAP_X11}"
EndSection
EOF_KB

# 3. Core workstation packages
gpo_pkg_install sddm avahi earlyoom ethtool zram flatpak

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

# 9. Neutral SDDM Qt6 QML greeter theme (linux-ad-gpo)
THEME_DIR="/usr/share/sddm/themes/linux-ad-gpo"
mkdir -p "$THEME_DIR" /usr/local/share/backgrounds /etc/sddm.conf.d /var/lib/sddm

cat > "$THEME_DIR/metadata.desktop" << 'EOF_META'
[SddmGreeterTheme]
Name=linux-ad-gpo
Description=Clean enterprise Active Directory login theme for KDE Plasma 6
Author=linux-ad-gpo
License=GPL-3.0-or-later
Type=sddm-theme
Version=2.0
MainScript=Main.qml
ConfigFile=theme.conf
QtVersion=6
EOF_META

cat > "$THEME_DIR/theme.conf" << EOF_TCONF
[General]
orgName=${ORG_NAME}
domainName=${DOMAIN}
healthUrl=${GPO_HEALTH_URL}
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
    color: "#0f172a"

    property string orgName: config.orgName || "Enterprise Linux"
    property string domainName: config.domainName || ""
    property string healthUrl: config.healthUrl || ""
    property bool serverOnline: false
    property string statusMsg: ""
    property int currentSessionIndex: sessionModel ? Math.max(0, sessionModel.lastIndex) : 0

    Image {
        id: bgImage
        anchors.fill: parent
        source: config.background ? ("file://" + config.background) : ""
        fillMode: Image.PreserveAspectCrop
        visible: status === Image.Ready
    }

    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: bgImage.visible ? "#660f172a" : "#0f172a" }
            GradientStop { position: 1.0; color: bgImage.visible ? "#bb020617" : "#1e293b" }
        }
    }

    Timer {
        interval: 15000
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
        interval: 1000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: clockText.text = Qt.formatDateTime(new Date(), "HH:mm  •  ddd dd MMM")
    }

    RowLayout {
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.margins: 24

        RowLayout {
            spacing: 8
            Rectangle {
                width: 10
                height: 10
                radius: 5
                color: root.serverOnline ? "#22c55e" : "#f59e0b"
            }
            Label {
                text: root.domainName + (root.serverOnline ? " • Online" : " • Cached")
                color: "#cbd5e1"
                font.pixelSize: 13
            }
        }

        Item { Layout.fillWidth: true }

        Label {
            id: clockText
            color: "#e2e8f0"
            font.pixelSize: 14
            font.weight: Font.Medium
        }
    }

    Rectangle {
        width: 390
        height: cardCol.implicitHeight + 56
        anchors.centerIn: parent
        radius: 14
        color: "#e6111827"
        border.color: "#334155"
        border.width: 1

        ColumnLayout {
            id: cardCol
            anchors.fill: parent
            anchors.margins: 28
            spacing: 14

            Label {
                text: root.orgName
                color: "#f8fafc"
                font.pixelSize: 22
                font.weight: Font.DemiBold
                Layout.alignment: Qt.AlignHCenter
            }

            Label {
                text: sddm.hostName || ""
                color: "#94a3b8"
                font.pixelSize: 13
                Layout.alignment: Qt.AlignHCenter
            }

            TextField {
                id: userInput
                Layout.fillWidth: true
                placeholderText: "Username"
                focus: true
                color: "#f8fafc"
                font.pixelSize: 14
                background: Rectangle {
                    radius: 8
                    color: "#1e293b"
                    border.color: userInput.activeFocus ? "#3b82f6" : "#334155"
                }
                onAccepted: passInput.forceActiveFocus()
            }

            TextField {
                id: passInput
                Layout.fillWidth: true
                placeholderText: "Password"
                echoMode: TextInput.Password
                color: "#f8fafc"
                font.pixelSize: 14
                background: Rectangle {
                    radius: 8
                    color: "#1e293b"
                    border.color: passInput.activeFocus ? "#3b82f6" : "#334155"
                }
                onAccepted: doLogin()
            }

            Button {
                Layout.fillWidth: true
                text: "Sign In"
                onClicked: doLogin()
                background: Rectangle {
                    radius: 8
                    color: parent.down ? "#1d4ed8" : "#2563eb"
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
                visible: root.statusMsg.length > 0
                text: root.statusMsg
                color: "#fca5a5"
                font.pixelSize: 12
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
            }
        }
    }

    RowLayout {
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        anchors.margins: 24
        spacing: 10

        Button {
            text: "Reboot"
            visible: sddm.canReboot
            onClicked: sddm.reboot()
        }
        Button {
            text: "Power Off"
            visible: sddm.canPowerOff
            onClicked: sddm.powerOff()
        }
    }

    function doLogin() {
        root.statusMsg = "";
        sddm.login(userInput.text.trim(), passInput.text, root.currentSessionIndex);
    }

    Connections {
        target: sddm
        function onLoginFailed() {
            root.statusMsg = "Authentication failed. Please check your credentials.";
            passInput.text = "";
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
EOF_BASE_BODY
}
