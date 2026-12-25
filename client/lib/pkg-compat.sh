#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Multi-distro package, unlock, SELinux, and mDNS helpers (Arch, Fedora, Debian/Kubuntu, openSUSE).

payload_pkg_helpers() {
cat << 'EOF_PKG_HELPERS'
GPO_DISTRO_ID="unknown"
GPO_PKG_MGR=""
if [ -r /etc/os-release ]; then
    # shellcheck source=/dev/null
    source /etc/os-release
    GPO_DISTRO_ID="${ID:-unknown}"
fi

if command -v pacman >/dev/null 2>&1; then
    GPO_PKG_MGR="pacman"
elif command -v dnf >/dev/null 2>&1; then
    GPO_PKG_MGR="dnf"
elif command -v apt-get >/dev/null 2>&1; then
    GPO_PKG_MGR="apt"
elif command -v zypper >/dev/null 2>&1; then
    GPO_PKG_MGR="zypper"
fi

_GPO_H=$(cat /etc/hostname 2>/dev/null || uname -n | cut -d. -f1)
echo "[$_GPO_H] Detected distro: ${PRETTY_NAME:-$GPO_DISTRO_ID} (pkg manager: ${GPO_PKG_MGR:-unknown})"

GPO_APT_UPDATED=0

gpo_selinux_relabel() {
    if command -v restorecon >/dev/null 2>&1; then
        restorecon -RF "$@" >/dev/null 2>&1 || true
    fi
}

gpo_pkg_unlock() {
    systemctl is-active --quiet packagekit.service 2>/dev/null && systemctl stop packagekit.service >/dev/null 2>&1 || true
    local _w=0
    case "$GPO_PKG_MGR" in
        pacman)
            if [ -f /var/lib/pacman/db.lck ]; then
                while pgrep -x pacman >/dev/null 2>&1 && [ "$_w" -lt 60 ]; do sleep 2; _w=$((_w + 2)); done
                [ -f /var/lib/pacman/db.lck ] && ! pgrep -x pacman >/dev/null 2>&1 && rm -f /var/lib/pacman/db.lck
            fi
            ;;
        dnf)
            while pgrep -x 'dnf|dnf5' >/dev/null 2>&1 && [ "$_w" -lt 60 ]; do sleep 2; _w=$((_w + 2)); done
            if [ -f /var/cache/dnf/metadata_lock.pid ]; then
                local _dpid
                _dpid=$(tr -dc '0-9' < /var/cache/dnf/metadata_lock.pid 2>/dev/null || true)
                if [ -z "$_dpid" ] || ! kill -0 "$_dpid" 2>/dev/null; then
                    rm -f /var/cache/dnf/metadata_lock.pid
                fi
            fi
            ;;
        apt)
            while pgrep -x 'apt|apt-get|dpkg|unattended-upgr' >/dev/null 2>&1 && [ "$_w" -lt 60 ]; do sleep 2; _w=$((_w + 2)); done
            if ! pgrep -x 'apt|apt-get|dpkg|unattended-upgr' >/dev/null 2>&1; then
                rm -f /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock /var/cache/apt/archives/lock
                DEBIAN_FRONTEND=noninteractive dpkg --configure -a >/dev/null 2>&1 || true
            fi
            ;;
        zypper)
            while pgrep -x zypper >/dev/null 2>&1 && [ "$_w" -lt 60 ]; do sleep 2; _w=$((_w + 2)); done
            if [ -f /var/run/zypp.pid ]; then
                local _zpid
                _zpid=$(tr -dc '0-9' < /var/run/zypp.pid 2>/dev/null || true)
                if [ -z "$_zpid" ] || ! kill -0 "$_zpid" 2>/dev/null; then
                    rm -f /var/run/zypp.pid
                fi
            fi
            ;;
    esac
}

gpo_pkg_install() {
    local -a pkgs=()
    local item
    for item in "$@"; do
        case "$GPO_PKG_MGR" in
            pacman)
                case "$item" in
                    sddm)     pkgs+=(sddm sddm-kcm) ;;
                    avahi)    pkgs+=(avahi nss-mdns) ;;
                    earlyoom) pkgs+=(earlyoom) ;;
                    ethtool)  pkgs+=(ethtool) ;;
                    curl)     pkgs+=(curl) ;;
                    flatpak)   pkgs+=(flatpak) ;;
                    nss_tools) pkgs+=(nss) ;;
                    shares)    pkgs+=(cifs-utils nfs-utils) ;;
                    ad_join)   pkgs+=(samba krb5 sssd openldap cyrus-sasl-gssapi bind) ;;
                    zram)     pkgs+=(zram-generator pacman-contrib) ;;
                    *)        pkgs+=("$item") ;;
                esac
                ;;
            dnf)
                case "$item" in
                    sddm)     pkgs+=(sddm sddm-kcm) ;;
                    avahi)    pkgs+=(avahi nss-mdns) ;;
                    earlyoom) pkgs+=(earlyoom) ;;
                    ethtool)  pkgs+=(ethtool) ;;
                    curl)     pkgs+=(curl) ;;
                    flatpak)   pkgs+=(flatpak) ;;
                    nss_tools) pkgs+=(nss-tools) ;;
                    shares)    pkgs+=(cifs-utils nfs-utils) ;;
                    ad_join)   pkgs+=(samba-common-tools krb5-workstation sssd sssd-ad sssd-tools oddjob oddjob-mkhomedir authselect bind-utils) ;;
                    zram)     pkgs+=(zram-generator) ;;
                    *)        pkgs+=("$item") ;;
                esac
                ;;
            apt)
                case "$item" in
                    sddm)     pkgs+=(sddm kde-config-sddm) ;;
                    avahi)    pkgs+=(avahi-daemon libnss-mdns) ;;
                    earlyoom) pkgs+=(earlyoom) ;;
                    ethtool)  pkgs+=(ethtool) ;;
                    curl)     pkgs+=(curl) ;;
                    flatpak)   pkgs+=(flatpak) ;;
                    nss_tools) pkgs+=(libnss3-tools) ;;
                    shares)    pkgs+=(cifs-utils nfs-common) ;;
                    ad_join)  pkgs+=(samba-common-bin krb5-user sssd sssd-ad sssd-tools libpam-sss libnss-sss libsasl2-modules-gssapi-mit dnsutils) ;;
                    zram)     pkgs+=(systemd-zram-generator) ;;
                    *)        pkgs+=("$item") ;;
                esac
                ;;
            zypper)
                case "$item" in
                    sddm)     pkgs+=(sddm) ;;
                    avahi)    pkgs+=(avahi nss-mdns) ;;
                    earlyoom) pkgs+=(earlyoom) ;;
                    ethtool)  pkgs+=(ethtool) ;;
                    curl)     pkgs+=(curl) ;;
                    flatpak)   pkgs+=(flatpak) ;;
                    nss_tools) pkgs+=(mozilla-nss-tools) ;;
                    shares)    pkgs+=(cifs-utils nfs-client) ;;
                    ad_join)  pkgs+=(samba-client krb5-client sssd sssd-ad sssd-tools pam-config bind-utils) ;;
                    zram)     pkgs+=(zram-generator) ;;
                    *)        pkgs+=("$item") ;;
                esac
                ;;
            *)
                echo "[$_GPO_H] ERROR: unsupported package manager (requires pacman, dnf, apt-get, or zypper)." >&2
                return 1
                ;;
        esac
    done

    [ "${#pkgs[@]}" -eq 0 ] && return 0
    gpo_pkg_unlock
    case "$GPO_PKG_MGR" in
        pacman)
            if ! pacman -S --noconfirm --needed "${pkgs[@]}" >/dev/null; then
                if [ -f /var/lib/pacman/db.lck ] && ! pgrep -x pacman >/dev/null 2>&1; then
                    gpo_pkg_unlock
                    pacman -S --noconfirm --needed "${pkgs[@]}" >/dev/null
                else
                    return 1
                fi
            fi
            ;;
        dnf)
            dnf install -y --skip-unavailable "${pkgs[@]}" >/dev/null 2>&1 || dnf install -y "${pkgs[@]}" >/dev/null
            ;;
        apt)
            if [ "$GPO_APT_UPDATED" = "0" ]; then
                DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=60 update -qq >/dev/null 2>&1 || true
                GPO_APT_UPDATED=1
            fi
            DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=60 install -y -qq "${pkgs[@]}" >/dev/null
            ;;
        zypper)
            if ! zypper --non-interactive --gpg-auto-import-keys install --no-recommends "${pkgs[@]}" >/dev/null 2>&1; then
                local _zp
                for _zp in "${pkgs[@]}"; do
                    gpo_pkg_unlock
                    zypper --non-interactive --gpg-auto-import-keys install --no-recommends "$_zp" >/dev/null 2>&1 || true
                done
            fi
            ;;
    esac
}

gpo_pkg_upgrade() {
    echo "[$_GPO_H] Upgrading system packages (${GPO_PKG_MGR})..."
    gpo_pkg_unlock
    case "$GPO_PKG_MGR" in
        pacman) pacman -Syu --noconfirm ;;
        dnf)    dnf upgrade -y ;;
        apt)    DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=60 update && DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=60 upgrade -y ;;
        zypper)
            if grep -qi "tumbleweed" /etc/os-release 2>/dev/null; then
                zypper --non-interactive dup
            else
                zypper --non-interactive update
            fi
            ;;
        *)      return 1 ;;
    esac
}

gpo_configure_nss_mdns() {
    [ -f /etc/nsswitch.conf ] || return 0
    if ! grep -qE '^hosts:.*mdns(4)?_minimal' /etc/nsswitch.conf; then
        local mod_name="mdns4_minimal"
        if [ "$GPO_PKG_MGR" = "pacman" ] || [ "$GPO_PKG_MGR" = "zypper" ]; then
            mod_name="mdns_minimal"
        fi
        sed -i -E "s/^hosts:[[:space:]]*mymachines[[:space:]]+/hosts: mymachines ${mod_name} [NOTFOUND=return] /; t; s/^hosts:[[:space:]]*files[[:space:]]+/hosts: files ${mod_name} [NOTFOUND=return] /" /etc/nsswitch.conf
    fi
}
EOF_PKG_HELPERS
}
