#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Module 00: Multi-distro Active Directory join (net ads join + Kerberos + SSSD dyndns_update + PAM/NSS).

payload_ad_join() {
cat << EOF_AD_VARS
DOMAIN="${DOMAIN}"
REALM="${REALM}"
WORKGROUP="${WORKGROUP}"
DC_HOSTNAME="${DC_HOSTNAME:-dc01}"
DC_FQDN="${DC_HOSTNAME:-dc01}.${DOMAIN}"
DC_SERVERS="${DC_SERVERS:-${DC_HOSTNAME:-dc01}.${DOMAIN}}"
SERVER_IP="${SERVER_IP}"
AD_JOIN_USER="${AD_JOIN_USER:-Administrator}"
AD_JOIN_OU="${AD_JOIN_OU:-Workstations}"
EOF_AD_VARS
cat << 'ADJOINSCRIPT'
set -e
EQ_SHORT=$(cat /etc/hostname 2>/dev/null || uname -n | cut -d. -f1)
TARGET_RAW="${TARGET_EQ_NAME:-$EQ_SHORT}"
if [[ "$TARGET_RAW" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    TARGET_EQ="$EQ_SHORT"
else
    TARGET_EQ="${TARGET_RAW%%.*}"
fi
TARGET_EQ_UP="${TARGET_EQ^^}"
DOMAIN="${DOMAIN:-ad.example.internal}"
REALM="${REALM:-${DOMAIN^^}}"
WORKGROUP="${WORKGROUP:-${DOMAIN%%.*}}"
WORKGROUP="${WORKGROUP^^}"
DC_FQDN="${DC_FQDN:-dc01.${DOMAIN}}"
DC_SERVERS="${DC_SERVERS:-${DC_FQDN}}"
SERVER_IP="${SERVER_IP:-10.10.0.10}"
AD_JOIN_USER="${AD_JOIN_USER:-Administrator}"
AD_JOIN_OU="${AD_JOIN_OU:-Workstations}"

echo "[$TARGET_EQ_UP] === Active Directory Join (${REALM}) on ${GPO_DISTRO_ID} (${GPO_PKG_MGR}) ==="

gpo_pkg_install ad_join avahi shares

# Set hostname if target is a valid NetBIOS name (not an IP address)
if ! [[ "$TARGET_EQ_UP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && [ "${EQ_SHORT^^}" != "$TARGET_EQ_UP" ] && [[ "$TARGET_EQ_UP" =~ ^[A-Z0-9][A-Z0-9-]{0,14}$ ]]; then
    echo "[$TARGET_EQ_UP] Setting hostname: ${EQ_SHORT} -> ${TARGET_EQ_UP}"
    hostnamectl set-hostname "$TARGET_EQ_UP" 2>/dev/null || printf '%s\n' "$TARGET_EQ_UP" > /etc/hostname
    EQ_SHORT="$TARGET_EQ_UP"
fi
HOST_NETBIOS="${EQ_SHORT%%.*}"
HOST_NETBIOS="${HOST_NETBIOS^^}"

# Ensure DC host entry and NTP sync (Kerberos requires <5 min clock skew)
if ! grep -qE "[[:space:]]${DC_FQDN}([[:space:]]|$)" /etc/hosts; then
    echo "${SERVER_IP} ${DC_FQDN} ${DC_HOSTNAME:-dc01}" >> /etc/hosts
fi

if systemctl list-unit-files chronyd.service >/dev/null 2>&1; then
    mkdir -p /etc/chrony.d
    echo "server ${SERVER_IP} iburst prefer" > /etc/chrony.d/10-linux-ad-gpo.conf
    systemctl enable --now chronyd.service 2>/dev/null || true
    systemctl restart chronyd.service 2>/dev/null || true
else
    mkdir -p /etc/systemd/timesyncd.conf.d
    printf '[Time]\nNTP=%s\n' "$SERVER_IP" > /etc/systemd/timesyncd.conf.d/10-linux-ad-gpo.conf
    systemctl enable --now systemd-timesyncd 2>/dev/null || true
    systemctl restart systemd-timesyncd 2>/dev/null || true
fi

# Point NetworkManager DNS to the AD DC if the domain does not resolve yet
if ! python3 -c "import socket; socket.getaddrinfo('${DOMAIN}', 389)" >/dev/null 2>&1; then
    if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then
        ACTIVE_CON=$(nmcli -t -f NAME,TYPE con show --active 2>/dev/null | awk -F: '$2 ~ /ethernet|wireless/ {print $1; exit}')
        if [ -n "$ACTIVE_CON" ]; then
            echo "[$HOST_NETBIOS] Pointing NetworkManager ('${ACTIVE_CON}') DNS to ${SERVER_IP}..."
            nmcli con mod "$ACTIVE_CON" ipv4.ignore-auto-dns yes ipv4.dns "$SERVER_IP" ipv4.dns-search "$DOMAIN" 2>/dev/null || true
            nmcli con up "$ACTIVE_CON" >/dev/null 2>&1 || true
            sleep 2
        fi
    fi
fi

# /etc/krb5.conf (preserve distro drop-ins like Fedora crypto-policies & sssd-kcm)
{
    if [ -d /etc/krb5.conf.d ]; then
        printf 'includedir /etc/krb5.conf.d/\n\n'
    fi
    cat << EOF_KRB5
[libdefaults]
    default_realm = ${REALM}
    dns_lookup_realm = false
    dns_lookup_kdc = true
    ticket_lifetime = 24h
    renew_lifetime = 7d
    forwardable = true
    rdns = false

[realms]
    ${REALM} = {
        kdc = ${DC_FQDN}
        admin_server = ${DC_FQDN}
        default_domain = ${DOMAIN}
    }

[domain_realm]
    .${DOMAIN} = ${REALM}
    ${DOMAIN} = ${REALM}
EOF_KRB5
} > /etc/krb5.conf
chmod 0644 /etc/krb5.conf

# Minimal domain-member /etc/samba/smb.conf
mkdir -p /etc/samba
cat << EOF_SMB > /etc/samba/smb.conf
[global]
    workgroup = ${WORKGROUP}
    realm = ${REALM}
    security = ADS
    kerberos method = secrets and keytab
    winbind refresh tickets = yes
    idmap config * : backend = tdb
    idmap config * : range = 3000-7999
    idmap config ${WORKGROUP} : backend = rid
    idmap config ${WORKGROUP} : range = 10000-999999
EOF_SMB
chmod 0644 /etc/samba/smb.conf

# Join AD via net ads join (idempotent)
ALREADY_JOINED=0
if [ -s /etc/krb5.keytab ] && net ads testjoin >/dev/null 2>&1; then
    ALREADY_JOINED=1
    echo "[$HOST_NETBIOS] ✔ Already joined to ${REALM}."
fi

if [ "$ALREADY_JOINED" = "0" ]; then
    if [ -n "${AD_PASS_FILE:-}" ] && [ -r "${AD_PASS_FILE}" ]; then
        AD_JOIN_PASS=$(cat "${AD_PASS_FILE}")
        rm -f "${AD_PASS_FILE}"
    fi
    if [ -z "${AD_JOIN_PASS:-}" ]; then
        echo "[$HOST_NETBIOS] ERROR: AD join password not provided." >&2
        exit 1
    fi
    AUTH_FILE="/dev/shm/.gpo_smb_auth_$$"
    (
        umask 077
        printf 'username=%s\npassword=%s\ndomain=%s\n' "$AD_JOIN_USER" "$AD_JOIN_PASS" "$WORKGROUP" > "$AUTH_FILE"
    )
    JOIN_OK=0
    if [ -n "$AD_JOIN_OU" ]; then
        # Samba `net ads join createcomputer=` requires top-down slash path (e.g. "Workstations/Sala_1"),
        # NOT LDAP DN format ("OU=Sala_1,OU=Workstations"). Normalize both transparently.
        AD_JOIN_OU_PATH="$AD_JOIN_OU"
        case "$AD_JOIN_OU_PATH" in
            *=*|*,*)
                _ou_parts=()
                IFS=',' read -r -a _raw_parts <<< "$AD_JOIN_OU_PATH"
                for _p in "${_raw_parts[@]}"; do
                    _p="${_p#"${_p%%[![:space:]]*}"}"
                    _p="${_p%"${_p##*[![:space:]]}"}"
                    case "${_p^^}" in
                        DC=*) continue ;;
                        OU=*|CN=*) _p="${_p#*=}" ;;
                    esac
                    [ -n "$_p" ] && _ou_parts+=("$_p")
                done
                AD_JOIN_OU_PATH=""
                for (( _i=${#_ou_parts[@]}-1; _i>=0; _i-- )); do
                    AD_JOIN_OU_PATH="${AD_JOIN_OU_PATH:+${AD_JOIN_OU_PATH}/}${_ou_parts[$_i]}"
                done
                ;;
        esac
        if [ -n "$AD_JOIN_OU_PATH" ] && net --authentication-file="$AUTH_FILE" ads join createcomputer="${AD_JOIN_OU_PATH}" -S "$DC_FQDN"; then
            JOIN_OK=1
        else
            echo "[$HOST_NETBIOS] WARN: could not join into ${AD_JOIN_OU_PATH:-$AD_JOIN_OU}; falling back to Computers container..."
        fi
    fi
    if [ "$JOIN_OK" = "0" ]; then
        net --authentication-file="$AUTH_FILE" ads join -S "$DC_FQDN"
    fi
    rm -f "$AUTH_FILE"
    chmod 0600 /etc/krb5.keytab 2>/dev/null || true
    echo "[$HOST_NETBIOS] ✔ Active Directory join complete (/etc/krb5.keytab ready)."
fi
unset AD_JOIN_PASS

# /etc/sssd/sssd.conf (explicit ad_server for c-ares 1.34+, native dyndns_update, userWorkstations filter)
mkdir -p /etc/sssd
EQ_NETBIOS=$(printf '%s' "${HOST_NETBIOS}" | tr -cd 'A-Z0-9_-')
cat << EOF_SSSD > /etc/sssd/sssd.conf
[sssd]
domains = ${DOMAIN}
config_file_version = 2
services = nss, pam

[pam]
pam_id_timeout = 5

[domain/${DOMAIN}]
ad_domain = ${DOMAIN}
ad_server = ${DC_SERVERS}
krb5_server = ${DC_SERVERS}
krb5_realm = ${REALM}
realmd_tags = manages-system joined-with-samba
cache_credentials = True
id_provider = ad
auth_provider = ad
chpass_provider = ad
krb5_store_password_if_offline = True
default_shell = /bin/bash
ldap_id_mapping = True
use_fully_qualified_names = False
fallback_homedir = /home/%u
access_provider = ad
ad_gpo_access_control = permissive
entry_cache_user_timeout = 60
ldap_user_gecos = displayName
dyndns_update = True
dyndns_refresh_interval = 43200
dyndns_update_ptr = True
dyndns_ttl = 3600
ad_access_filter = (|(!(userWorkstations=*))(userWorkstations=${EQ_NETBIOS})(userWorkstations=*,${EQ_NETBIOS})(userWorkstations=${EQ_NETBIOS},*)(userWorkstations=*,${EQ_NETBIOS},*))
EOF_SSSD
chown root:root /etc/sssd/sssd.conf
chmod 0600 /etc/sssd/sssd.conf

# Configure PAM & NSS per distribution
case "$GPO_PKG_MGR" in
    dnf)
        command -v authselect >/dev/null 2>&1 && authselect select sssd with-mkhomedir --force >/dev/null 2>&1 || true
        systemctl enable --now oddjobd.service 2>/dev/null || true
        systemctl enable --now sssd-kcm.socket 2>/dev/null || true
        ;;
    apt)
        command -v pam-auth-update >/dev/null 2>&1 && DEBIAN_FRONTEND=noninteractive pam-auth-update --enable sss mkhomedir >/dev/null 2>&1 || true
        ;;
    zypper)
        if command -v pam-config >/dev/null 2>&1; then
            pam-config --add --sss >/dev/null 2>&1 || true
            pam-config --add --mkhomedir >/dev/null 2>&1 || true
            pam-config --update >/dev/null 2>&1 || true
        fi
        ;;
    pacman)
        if [ -f /etc/pam.d/system-auth ]; then
            cp -n /etc/pam.d/system-auth /etc/pam.d/system-auth.pre-gpo 2>/dev/null || true
            python3 - << 'PYPAM_ARCH'
import re
from pathlib import Path
p = Path("/etc/pam.d/system-auth")
lines = p.read_text(encoding="utf-8").splitlines()
has_sss = any("pam_sss.so" in l for l in lines)
out = []
a_auth = a_acct = a_pass = a_sess = False
if has_sss:
    for line in lines:
        s = line.strip()
        if s.startswith("auth") and "pam_unix.so" in s and re.search(r"\[success=1\b", s):
            line = re.sub(r"\[success=1\s+default=bad\]", "[success=2 default=ignore]", line)
            line = re.sub(r"\[success=1\b", "[success=2", line)
        elif s.startswith("auth") and "pam_sss.so" in s and "sufficient" in s:
            line = "auth       [success=1 default=bad]     pam_sss.so           forward_pass"
        elif s.startswith("password") and "pam_unix.so" in s and "required" in s:
            line = line.replace("required", "sufficient", 1)
        elif s.startswith("password") and "pam_sss.so" in s:
            line = "password   required                    pam_sss.so"
        out.append(line)
else:
    for line in lines:
        s = line.strip()
        if not a_auth and s.startswith("auth") and "pam_unix.so" in s:
            if re.search(r"\[success=1\b", s):
                fixed = re.sub(r"\[success=1\s+default=bad\]", "[success=2 default=ignore]", line)
                fixed = re.sub(r"\[success=1\b", "[success=2", fixed)
                out.append(fixed)
                out.append("auth       [success=1 default=bad]     pam_sss.so           forward_pass")
            else:
                out.append(line.replace("required", "sufficient") if "required" in s else line)
                out.append("auth       sufficient                  pam_sss.so forward_pass")
            a_auth = True
            continue
        if not a_acct and s.startswith("account") and "pam_unix.so" in s:
            out.append(line)
            out.append("account    [default=bad success=ok user_unknown=ignore authinfo_unavail=ignore] pam_sss.so")
            a_acct = True
            continue
        if not a_pass and s.startswith("password") and "pam_unix.so" in s:
            out.append(line.replace("required", "sufficient", 1) if "required" in s else line)
            out.append("password   required                    pam_sss.so")
            a_pass = True
            continue
        if not a_sess and s.startswith("session") and "pam_unix.so" in s:
            out.append(line)
            out.append("session    optional                    pam_sss.so")
            a_sess = True
            continue
        out.append(line)
if not any("pam_mkhomedir.so" in l for l in out):
    out.append("session    required                    pam_mkhomedir.so skel=/etc/skel umask=0077")
p.write_text("\n".join(out) + "\n", encoding="utf-8")
PYPAM_ARCH
        fi
        ;;
esac

if [ -f /etc/nsswitch.conf ]; then
    cp -n /etc/nsswitch.conf /etc/nsswitch.conf.pre-gpo 2>/dev/null || true
    for db in passwd group shadow; do
        if grep -qE "^${db}:" /etc/nsswitch.conf && ! grep -qE "^${db}:.*\bsss\b" /etc/nsswitch.conf; then
            sed -i -E "s/^(${db}:.*)$/\1 sss/" /etc/nsswitch.conf
        fi
    done
fi
gpo_configure_nss_mdns
gpo_selinux_relabel /etc/sssd /etc/krb5.conf /etc/krb5.keytab /etc/samba /etc/nsswitch.conf

systemctl disable --now smb nmb winbind smbd nmbd 2>/dev/null || true
systemctl enable --now sssd.service
systemctl restart sssd.service
sleep 2

_JOIN_CC="/tmp/krb5cc_gpo_join_$$"
if KRB5CCNAME="FILE:${_JOIN_CC}" kinit -k "${HOST_NETBIOS}\$@${REALM}" >/dev/null 2>&1; then
    KRB5CCNAME="FILE:${_JOIN_CC}" kdestroy >/dev/null 2>&1 || true
    rm -f "$_JOIN_CC"
    echo "[$HOST_NETBIOS] ✔ Machine Kerberos ticket (${HOST_NETBIOS}\$@${REALM}) verified."
else
    rm -f "$_JOIN_CC"
    echo "[$HOST_NETBIOS] WARN: machine kinit not ready yet (verify DNS/NTP)."
fi
ADJOINSCRIPT
}
