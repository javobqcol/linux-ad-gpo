#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Module 01 (Core): Samba 4 AD DC, Internal DNS, Chrony NTP, Avahi mDNS, ZRAM, neutral shares & base OUs.

run_mod_01_samba_ad() {
    ui_section "Module 1/3" "Samba 4 Active Directory DC + DNS + Chrony + Avahi" \
        "Provisioning Samba AD DC, Kerberos, Chrony NTP (MS-SNTP), Avahi mDNS, and neutral shares."

    export DEBIAN_FRONTEND=noninteractive

    if command -v debconf-set-selections >/dev/null 2>&1; then
        {
            echo "krb5-config krb5-config/default_realm string ${REALM}"
            echo "krb5-config krb5-config/kerberos_servers string ${DC_HOSTNAME}.${DOMAIN}"
            echo "krb5-config krb5-config/admin_server string ${DC_HOSTNAME}.${DOMAIN}"
        } | debconf-set-selections 2>/dev/null || true
    fi

    # Enable official Debian backports for actively supported Samba series (e.g. 4.25.x on Debian 13 Trixie)
    local samba_bp_target=""
    local os_id="" os_codename=""
    if [ -r /etc/os-release ]; then
        os_id=$(awk -F= '/^ID=/{gsub(/"/,"",$2); print $2; exit}' /etc/os-release)
        os_codename=$(awk -F= '/^VERSION_CODENAME=/{gsub(/"/,"",$2); print $2; exit}' /etc/os-release)
    fi
    if [ "${USE_SAMBA_BACKPORTS:-1}" = "1" ] && [ "$os_id" = "debian" ] && [ -n "$os_codename" ]; then
        local bp_suite="${os_codename}-backports"
        local bp_file="/etc/apt/sources.list.d/${bp_suite}.sources"
        local created_bp=0
        if ! grep -rqE "(^|[[:space:]])${bp_suite}([[:space:]]|$)" /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null; then
            cat << EOF_BP > "$bp_file"
Types: deb
URIs: https://deb.debian.org/debian
Suites: ${bp_suite}
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
EOF_BP
            chmod 0644 "$bp_file"
            created_bp=1
        fi
        if apt-get update >> "$INSTALL_LOG" 2>&1 && apt-cache policy -t "$bp_suite" samba 2>/dev/null | grep -q "$bp_suite"; then
            samba_bp_target="$bp_suite"
            ui_ok "Official Debian '${bp_suite}' enabled for actively supported Samba packages"
        else
            [ "$created_bp" = "1" ] && rm -f "$bp_file"
            ui_warn "Could not reach '${bp_suite}'; falling back to standard Debian '${os_codename}' Samba packages"
        fi
    fi

    ui_run "Updating APT package lists" apt-get update
    if [ -n "$samba_bp_target" ]; then
        ui_run "Installing Samba AD DC & Winbind from official ${samba_bp_target}" \
            apt-get install -y -t "$samba_bp_target" \
            samba samba-dsdb-modules samba-vfs-modules winbind \
            libpam-winbind libnss-winbind ldb-tools smbclient
        ui_run "Installing Kerberos, Chrony, Avahi, ZRAM, and SMART tools" \
            apt-get install -y \
            krb5-user krb5-config dnsutils acl attr openssl \
            chrony avahi-daemon libnss-mdns avahi-utils \
            zram-tools smartmontools
    else
        ui_run "Installing Samba AD DC, Winbind, Kerberos, Chrony, Avahi, ZRAM, and SMART tools" \
            apt-get install -y \
            samba samba-dsdb-modules samba-vfs-modules winbind \
            libpam-winbind libnss-winbind krb5-user krb5-config \
            ldb-tools smbclient dnsutils acl attr openssl \
            chrony avahi-daemon libnss-mdns avahi-utils \
            zram-tools smartmontools
    fi

    # Ensure mDNS (*.local) resolution in /etc/nsswitch.conf for LAN printers and non-domain devices
    if [ -f /etc/nsswitch.conf ] && ! grep -qE '^hosts:.*mdns4?_minimal' /etc/nsswitch.conf; then
        sed -i -E 's/^hosts:[[:space:]]*files[[:space:]]+/hosts:          files mdns4_minimal [NOTFOUND=return] /' /etc/nsswitch.conf
    fi
    ui_run "Enabling Avahi mDNS (*.local LAN discovery)" systemctl enable --now avahi-daemon

    # Configure ZRAM swap if available
    if [ -f /etc/default/zramswap ]; then
        cat << 'EOF_ZRAM' > /etc/default/zramswap
ALGO=lz4
PERCENT=50
PRIORITY=100
EOF_ZRAM
        systemctl enable --now zramswap.service >> "$INSTALL_LOG" 2>&1 || true
        ui_ok "ZRAM configured (LZ4, 50%)"
    fi

    # Set FQDN hostname and clean /etc/hosts (remove 127.0.1.1 which breaks Samba DNS registration)
    ui_step "Configuring hostname (${DC_HOSTNAME}.${DOMAIN}) and /etc/hosts"
    hostnamectl set-hostname "${DC_HOSTNAME}.${DOMAIN}"
    systemctl restart avahi-daemon >> "$INSTALL_LOG" 2>&1 || true
    sed -i "/^127\.0\.1\.1[[:space:]]/d" /etc/hosts
    sed -i "/[[:space:]]${DC_HOSTNAME}\.${DOMAIN}/d" /etc/hosts
    echo "${DC_IP} ${DC_HOSTNAME}.${DOMAIN} ${DC_HOSTNAME}" >> /etc/hosts
    ui_ok "/etc/hosts updated (${DC_IP} -> ${DC_HOSTNAME}.${DOMAIN})"

    # Free UDP/TCP port 53 for Samba Internal DNS
    if systemctl is-active --quiet systemd-resolved 2>/dev/null; then
        ui_run "Disabling systemd-resolved to free DNS port 53" systemctl disable --now systemd-resolved
        rm -f /etc/resolv.conf
    fi

    systemctl stop smbd nmbd winbind >> "$INSTALL_LOG" 2>&1 || true
    systemctl disable smbd nmbd winbind >> "$INSTALL_LOG" 2>&1 || true
    systemctl unmask samba-ad-dc >> "$INSTALL_LOG" 2>&1 || true

    # Provision AD domain only if sam.ldb does not exist yet (idempotent)
    if [ ! -f /var/lib/samba/private/sam.ldb ]; then
        rm -f /etc/samba/smb.conf
        ui_run "Provisioning Samba 4 Active Directory domain (${REALM} / ${WORKGROUP})" \
            samba-tool domain provision \
                --server-role=dc \
                --use-rfc2307 \
                --dns-backend=SAMBA_INTERNAL \
                --realm="${REALM}" \
                --domain="${WORKGROUP}" \
                --adminpass="${AD_ADMIN_PASS}" \
                --option="dns forwarder = ${DNS_FORWARDER}"
    else
        ui_info "Existing Samba AD database detected (/var/lib/samba/private/sam.ldb); preserving directory."
    fi

    cp -f /var/lib/samba/private/krb5.conf /etc/krb5.conf
    ui_ok "Kerberos configured at /etc/krb5.conf"

    # Wallpapers directory (served over HTTPS :8760 /api/v1/wallpapers), decoupled shares.d/, and SYSVOL linux-gpo store
    ui_step "Creating wallpapers dir, decoupled Samba shares.d/, and SYSVOL linux-gpo store"
    mkdir -p \
        /srv/samba/wallpapers \
        /srv/samba/shares \
        /etc/samba/shares.d \
        "/var/lib/samba/sysvol/${DOMAIN}/linux-gpo/policies"

    chmod 0755 /srv/samba /srv/samba/wallpapers /srv/samba/shares /etc/samba/shares.d
    if [ ! -f /etc/samba/shares.conf ]; then
        cat << 'EOF_SHARES_INC' > /etc/samba/shares.conf
# Auto-generated from /etc/samba/shares.d/*.conf by linux-ad-gpo-share.
# Keep /etc/samba/smb.conf pure AD DC; add optional shares via linux-ad-gpo-share.
EOF_SHARES_INC
        chmod 0644 /etc/samba/shares.conf
    fi
    ui_ok "Directories and /etc/samba/shares.d/ ready"

    ui_step "Writing pure AD DC /etc/samba/smb.conf"
    [ -f /etc/samba/smb.conf ] && cp -f /etc/samba/smb.conf "/etc/samba/smb.conf.pre-installer.$(date +%s)"
    cat << EOF_SMB > /etc/samba/smb.conf
[global]
    dns forwarder = ${DNS_FORWARDER}
    netbios name = ${DC_HOSTNAME^^}
    realm = ${REALM}
    server role = active directory domain controller
    workgroup = ${WORKGROUP}
    idmap_ldb:use rfc2307 = yes
    idmap_ldb:use xidmap = yes
    allow dns updates = secure only

    vfs objects = dfs_samba4 acl_xattr
    map acl inherit = yes
    store dos attributes = yes

    socket options = TCP_NODELAY
    deadtime = 0
    keepalive = 300

    posix locking = no
    strict locking = no
    oplocks = yes

    include = /etc/samba/shares.conf

[netlogon]
    path = /var/lib/samba/sysvol/${DOMAIN}/scripts
    read only = No

[sysvol]
    path = /var/lib/samba/sysvol
    read only = No
EOF_SMB
    ui_ok "/etc/samba/smb.conf generated (pure AD DC + include /etc/samba/shares.conf)"

    # Protect /etc/resolv.conf from DHCP/NetworkManager overwrites
    if [ -f /etc/dhcpcd.conf ] && ! head -n 20 /etc/dhcpcd.conf | grep -qE '^[[:space:]]*nohook[[:space:]]+resolv\.conf'; then
        local tmp_dhcpcd
        tmp_dhcpcd=$(mktemp)
        {
            echo "# linux-ad-gpo: keep /etc/resolv.conf pointing to Samba AD DNS"
            echo "nohook resolv.conf"
            grep -vE '^[[:space:]]*nohook[[:space:]]+resolv\.conf' /etc/dhcpcd.conf
        } > "$tmp_dhcpcd"
        install -m 0644 -o root -g root "$tmp_dhcpcd" /etc/dhcpcd.conf
        rm -f "$tmp_dhcpcd"
    fi
    if [ -d /etc/NetworkManager/conf.d ]; then
        printf '[main]\ndns=none\n' > /etc/NetworkManager/conf.d/99-linux-ad-gpo-dns.conf
    fi

    local resolv_ns="127.0.0.1"
    if ip -o -4 addr show 2>/dev/null | grep -qw "${DC_IP}"; then
        resolv_ns="${DC_IP}"
    fi
    rm -f /etc/resolv.conf
    cat << EOF_RESOLV > /etc/resolv.conf
search ${DOMAIN}
nameserver ${resolv_ns}
EOF_RESOLV
    chmod 0644 /etc/resolv.conf

    ui_run "Enabling and starting samba-ad-dc" systemctl enable --now samba-ad-dc
    sleep 3

    # Apply domain password policy preset (strict corporate vs relaxed)
    if [ "${AD_PWD_PROFILE:-strict}" = "relaxed" ]; then
        ui_run "Applying Relaxed password policy (min 6, no complexity, no expiry, no lockout)" \
            samba-tool domain passwordsettings set \
            --complexity=off \
            --min-pwd-length=6 \
            --min-pwd-age=0 \
            --max-pwd-age=0 \
            --history-length=0 \
            --account-lockout-threshold=0
    else
        ui_run "Applying Strict corporate password policy (min 8, complex, 90d, lockout 5)" \
            samba-tool domain passwordsettings set \
            --complexity=on \
            --min-pwd-length=8 \
            --min-pwd-age=1 \
            --max-pwd-age=90 \
            --history-length=12 \
            --account-lockout-threshold=5
    fi

    # Chrony NTP with MS-SNTP signing for AD clients
    ui_step "Configuring Chrony NTP for ${SUBNET_ADDR}/${NET_PREFIX} (MS-SNTP)"
    mkdir -p /etc/chrony/conf.d
    {
        echo "# Generated by linux-ad-gpo server installer"
        echo "allow ${SUBNET_ADDR}/${NET_PREFIX}"
        echo "local stratum 10"
        if [ -d /var/lib/samba/ntp_signd ]; then
            echo "ntpsigndsocket /var/lib/samba/ntp_signd"
        fi
    } > /etc/chrony/conf.d/linux-ad-gpo-ntp.conf
    if [ -d /var/lib/samba/ntp_signd ] && getent group _chrony >/dev/null 2>&1; then
        chgrp _chrony /var/lib/samba/ntp_signd 2>/dev/null || true
        chmod 0750 /var/lib/samba/ntp_signd 2>/dev/null || true
    fi
    ui_run "Enabling and restarting Chrony NTP" bash -c "systemctl enable chrony && systemctl restart chrony"

    # Ensure Domain Users has a deterministic RFC2307 gidNumber (10000) for enterprise NFSv4/UNIX consistency
    if ! ldbsearch -H /var/lib/samba/private/sam.ldb '(&(objectClass=group)(cn=Domain Users))' gidNumber 2>/dev/null | grep -qi '^gidNumber:'; then
        local du_dn
        du_dn=$(ldbsearch -H /var/lib/samba/private/sam.ldb '(&(objectClass=group)(cn=Domain Users))' dn 2>/dev/null | awk '/^dn: /{print substr($0,5); exit}')
        if [ -n "$du_dn" ]; then
            printf 'dn: %s\nchangetype: modify\nreplace: gidNumber\ngidNumber: 10000\n' "$du_dn" \
                | ldbmodify -H /var/lib/samba/private/sam.ldb >> "$INSTALL_LOG" 2>&1 || true
        fi
    fi

    # Neutral baseline OUs (idempotent)
    ui_step "Creating neutral baseline OUs (Workstations, Users, Groups)"
    local ou_name
    for ou_name in Workstations Users Groups; do
        samba-tool ou create "OU=${ou_name}" >> "$INSTALL_LOG" 2>&1 || true
    done
    ui_ok "Neutral baseline OUs ready"

    # Create reverse DNS zone automatically for PTR / SSSD dyndns_update_ptr
    if [ -n "${AD_ADMIN_PASS:-}" ] && [ -n "${REV_ZONE:-}" ]; then
        if ! samba-tool dns zonelist 127.0.0.1 -U "Administrator%${AD_ADMIN_PASS}" 2>/dev/null | grep -q "${REV_ZONE}"; then
            if samba-tool dns zonecreate 127.0.0.1 "${REV_ZONE}" -U "Administrator%${AD_ADMIN_PASS}" >> "$INSTALL_LOG" 2>&1; then
                ui_ok "Reverse DNS zone created (${REV_ZONE})"
            else
                ui_warn "Could not create reverse zone ${REV_ZONE}; create manually with samba-tool dns zonecreate."
            fi
        else
            ui_ok "Reverse DNS zone already exists (${REV_ZONE})"
        fi
    fi

    ui_ok "Module 1 complete: Samba 4 AD DC active on ${DC_IP} (${REALM})"
}
