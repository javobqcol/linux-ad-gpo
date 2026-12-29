#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# linux-ad-gpo — Post-install Samba Domain Member file server provisioner.
#
# Run from the PRIMARY DC (dc01) targeting a clean Debian 13 host with a STATIC IP.
# Follows the official Samba recommendation: keep file serving separate from the AD DC.

set -euo pipefail

CONF_FILE="${LINUX_AD_GPO_CONF:-/etc/linux-ad-gpo/server.conf}"
TARGET_IP=""
TARGET_HOST=""
DC2_IP=""
SSH_USER="admin"
AD_USER="Administrator"
SSH_PASS="${SSH_PASS:-}"
AD_PASS="${AD_PASS:-}"
DO_DRY_RUN=0
COPY_SHARES=0

if [ -r "$CONF_FILE" ]; then
    # shellcheck source=/dev/null
    source "$CONF_FILE"
fi
DOMAIN="${DOMAIN:-}"
REALM="${REALM:-}"
WORKGROUP="${WORKGROUP:-}"
DC1_IP="${SERVER_IP:-}"
DC1_HOST="${DC_HOSTNAME:-dc01}"

usage() {
    cat << 'EOF_USAGE'
Usage: sudo linux-ad-gpo-add-fileserver --host <STATIC_IP> --hostname <files01> [options]

Provision a clean Debian 13 server (with a static IP) as a Samba Domain Member
file server joined to this AD domain.

Creates:
  - //files01.<domain>/Users   (/srv/samba/users, mode 1730 sticky per-user)
  - //files01.<domain>/Shared  (/srv/samba/shared, writable by Domain Users)

Options:
  --host <IP>        Static IP address of the new file server (required)
  --hostname <name>  Short hostname for the file server (e.g. files01) (required)
  --dc2 <IP>         Optional secondary DC IP to add as fallback DNS
  --ssh-user <user>  SSH user with sudo on the target (default: admin)
  --ad-user <user>   AD Domain Admin account (default: Administrator)
  --dry-run          Print the provisioning plan without touching the remote host
  --copy-shares      Copy existing Samba shares from dc01 to files01 (by name, never deletes source)
  -h, --help         Show this help and exit
EOF_USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --host) TARGET_IP="$2"; shift 2 ;;
        --hostname) TARGET_HOST="$2"; shift 2 ;;
        --dc2) DC2_IP="$2"; shift 2 ;;
        --ssh-user) SSH_USER="$2"; shift 2 ;;
        --ad-user) AD_USER="$2"; shift 2 ;;
        --dry-run) DO_DRY_RUN=1; shift ;;
        --copy-shares) COPY_SHARES=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done

[ -n "$TARGET_IP" ] && [ -n "$TARGET_HOST" ] || { usage >&2; exit 1; }
[ -n "$DOMAIN" ] && [ -n "$REALM" ] && [ -n "$DC1_IP" ] || {
    echo "ERROR: Missing DOMAIN/REALM/SERVER_IP in ${CONF_FILE}. Run on primary DC." >&2
    exit 1
}
[ -n "$WORKGROUP" ] || WORKGROUP="$(printf '%s' "${DOMAIN%%.*}" | tr '[:lower:]' '[:upper:]')"

TARGET_HOST="$(printf '%s' "$TARGET_HOST" | tr '[:upper:]' '[:lower:]')"
TARGET_FQDN="${TARGET_HOST}.${DOMAIN}"
DC1_FQDN="${DC1_HOST}.${DOMAIN}"

if [ "$DO_DRY_RUN" = "1" ]; then
    echo "=== Dry run: Add Samba Domain Member File Server ==="
    echo "  Primary DC:   ${DC1_FQDN} (${DC1_IP})"
    [ -n "$DC2_IP" ] && echo "  Secondary DC: ${DC2_IP}"
    echo "  File Server:  ${TARGET_FQDN} (${TARGET_IP})"
    echo "  Domain/Realm: ${DOMAIN} / ${REALM} (WORKGROUP=${WORKGROUP})"
    echo "Steps that would run on ${TARGET_IP}:"
    echo "  1. Set hostname=${TARGET_FQDN}, /etc/hosts, and DNS -> ${DC1_IP}${DC2_IP:+,${DC2_IP}}"
    echo "  2. Install samba, winbind, libnss-winbind, libpam-winbind, krb5-user, chrony, acl, attr"
    echo "  3. Configure /etc/krb5.conf, /etc/nsswitch.conf, and /etc/samba/smb.conf (security=ADS)"
    echo "  4. Join ${DOMAIN} with 'net ads join' and start winbind + smbd"
    echo "  5. Create /srv/samba/users (1730 sticky) and /srv/samba/shared"
    if [ "$COPY_SHARES" = "1" ]; then
        echo "  6. Copy existing shares from dc01 -> ${TARGET_FQDN} (by name, never deletes source on dc01)"
    fi
    echo "Manual step after finish:"
    echo "  - Point GPO Shares / Folder Redirection to //${TARGET_FQDN}/Users or //${TARGET_FQDN}/Shared."
    exit 0
fi

[ "${EUID:-$(id -u)}" -eq 0 ] || { echo "ERROR: Run with sudo." >&2; exit 1; }
command -v ssh >/dev/null 2>&1 || { echo "ERROR: ssh client not installed." >&2; exit 1; }

if [ -z "$SSH_PASS" ]; then
    read -r -s -p "SSH / sudo password for ${SSH_USER}@${TARGET_IP} (blank if key auth): " SSH_PASS
    echo ""
fi
if [ -z "$AD_PASS" ]; then
    read -r -s -p "AD password for ${AD_USER}@${REALM}: " AD_PASS
    echo ""
fi
[ -n "$AD_PASS" ] || { echo "ERROR: AD password cannot be empty." >&2; exit 1; }

SSH_OPTS=(-o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
_run_ssh() {
    if [ -n "$SSH_PASS" ] && command -v sshpass >/dev/null 2>&1; then
        SSHPASS="$SSH_PASS" sshpass -e ssh "${SSH_OPTS[@]}" "$@"
    else
        ssh "${SSH_OPTS[@]}" "$@"
    fi
}

REMOTE_SCRIPT="$(mktemp /tmp/add_filesrv_XXXXXX.sh)"
trap 'rm -f "$REMOTE_SCRIPT"' EXIT
chmod 0600 "$REMOTE_SCRIPT"

cat > "$REMOTE_SCRIPT" << EOF_REM
#!/usr/bin/env bash
set -euo pipefail
TARGET_IP='${TARGET_IP}'
TARGET_HOST='${TARGET_HOST}'
TARGET_FQDN='${TARGET_FQDN}'
DC1_IP='${DC1_IP}'
DC1_FQDN='${DC1_FQDN}'
DC2_IP='${DC2_IP}'
DOMAIN='${DOMAIN}'
REALM='${REALM}'
WORKGROUP='${WORKGROUP}'
AD_USER='${AD_USER}'

IFS= read -r AD_PASS

echo "==> [1/5] Setting hostname, /etc/hosts, and DNS..."
hostnamectl set-hostname "\${TARGET_FQDN}"
sed -i "/[[:space:]]\${TARGET_HOST}\(\$\|[[:space:]]\)/d; /[[:space:]]\${TARGET_FQDN}\(\$\|[[:space:]]\)/d" /etc/hosts
printf '%s %s %s\n' "\${TARGET_IP}" "\${TARGET_FQDN}" "\${TARGET_HOST}" >> /etc/hosts
grep -q "\${DC1_FQDN}" /etc/hosts || printf '%s %s %s\n' "\${DC1_IP}" "\${DC1_FQDN}" "${DC1_HOST}" >> /etc/hosts
{
    printf 'search %s\n' "\${DOMAIN}"
    printf 'nameserver %s\n' "\${DC1_IP}"
    [ -n "\${DC2_IP}" ] && printf 'nameserver %s\n' "\${DC2_IP}"
} > /etc/resolv.conf

echo "==> [2/5] Installing Samba, Winbind, Kerberos, chrony, and ACL tools..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq samba winbind libnss-winbind libpam-winbind krb5-user smbclient chrony acl attr
systemctl enable --now chrony >/dev/null 2>&1 || true

echo "==> [3/5] Configuring Kerberos, nsswitch, and Samba Domain Member (security = ADS)..."
cat > /etc/krb5.conf << EOF_KRB
[libdefaults]
    default_realm = \${REALM}
    dns_lookup_realm = false
    dns_lookup_kdc = true
EOF_KRB

[ -f /etc/samba/smb.conf ] && cp -a /etc/samba/smb.conf "/etc/samba/smb.conf.orig.\$(date +%s)"
cat > /etc/samba/smb.conf << EOF_SMB
[global]
    workgroup = \${WORKGROUP}
    security = ADS
    realm = \${REALM}
    winbind refresh tickets = yes
    winbind use default domain = yes
    vfs objects = acl_xattr
    map acl inherit = yes
    store dos attributes = yes
    idmap config * : backend = tdb
    idmap config * : range = 3000-7999
    idmap config \${WORKGROUP} : backend = rid
    idmap config \${WORKGROUP} : range = 10000-999999
    template shell = /bin/bash
    template homedir = /home/%U

[Users]
    path = /srv/samba/users
    read only = no
    valid users = @"\${WORKGROUP}\\Domain Users"
    create mask = 0600
    directory mask = 0700

[Shared]
    path = /srv/samba/shared
    read only = no
    valid users = @"\${WORKGROUP}\\Domain Users"
    create mask = 0660
    directory mask = 0770

include = /etc/samba/shares.conf
EOF_SMB
touch /etc/samba/shares.conf
mkdir -p /etc/samba/shares.d /srv/samba/shares

# Ensure NSS resolves AD accounts via winbind
sed -i 's/^passwd:.*/passwd: files systemd winbind/' /etc/nsswitch.conf
sed -i 's/^group:.*/group: files systemd winbind/' /etc/nsswitch.conf

echo "==> [4/5] Joining \${DOMAIN} as Domain Member and starting winbind/smbd..."
net ads join -U "\${AD_USER}%\${AD_PASS}"
unset AD_PASS

systemctl enable --now winbind smbd
systemctl restart winbind smbd
sleep 2

echo "==> [5/5] Creating share directories with safe permissions..."
mkdir -p /srv/samba/users /srv/samba/shared
chown "root:Domain Users" /srv/samba/users /srv/samba/shared 2>/dev/null || chown root:root /srv/samba/users /srv/samba/shared
# Sticky bit 1730 on [Users] prevents cross-user deletion/browsing (matches linux-ad-gpo R-41)
chmod 1730 /srv/samba/users
chmod 0770 /srv/samba/shared

wbinfo -t || true
wbinfo -u | head -n 5 || true
EOF_REM

echo "==> Provisioning file server ${TARGET_FQDN} (${TARGET_IP})..."
{
    printf '%s\n' "$SSH_PASS"
    printf '%s\n' "$AD_PASS"
    cat "$REMOTE_SCRIPT"
} | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
    "set -e; IFS= read -r _P; IFS= read -r _ADP; _S=\$(mktemp /tmp/fs_XXXXXX.sh); trap 'rm -f \$_S' EXIT; cat > \$_S; chmod 0700 \$_S; if [ \"\$(id -u)\" -eq 0 ]; then printf '%s\n' \"\$_ADP\" | bash \$_S; elif [ -n \"\$_P\" ]; then printf '%s\n' \"\$_P\" | sudo -S -p '' env ADP=\"\$_ADP\" bash -c 'printf \"%s\n\" \"\$ADP\" | bash \"\$1\"' _ \$_S; else printf '%s\n' \"\$_ADP\" | sudo -n bash \$_S; fi"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "✔ File server ${TARGET_FQDN} (${TARGET_IP}) joined!"

if [ "$COPY_SHARES" = "1" ]; then
    echo ""
    echo "==> Copying existing Samba shares from ${DC1_FQDN} to ${TARGET_FQDN} (source will NOT be deleted)..."
    # Discover share name|path|readonly from /etc/samba/shares.conf (or legacy /srv/samba/shares/*)
    SHARE_LIST="$(python3 - << 'PYDISC'
import configparser, pathlib, re
shares = []
conf = pathlib.Path("/etc/samba/shares.conf")
if conf.is_file():
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(conf, encoding="utf-8")
        for sec in cp.sections():
            if sec.lower() in {"global", "sysvol", "netlogon", "printers", "print$"}:
                continue
            p = cp.get(sec, "path", fallback="").strip()
            ro = cp.get(sec, "read only", fallback="no").strip().lower() in {"yes", "true", "1"}
            if p and pathlib.Path(p).is_dir():
                shares.append((sec, p, "yes" if ro else "no"))
    except Exception:
        pass
if not shares:
    for root in (pathlib.Path("/srv/samba/users"), pathlib.Path("/srv/samba/shared")):
        if root.is_dir():
            shares.append((root.name.capitalize(), str(root), "no"))
    extra = pathlib.Path("/srv/samba/shares")
    if extra.is_dir():
        for d in sorted(extra.iterdir()):
            if d.is_dir() and re.match(r"^[A-Za-z0-9._-]+$", d.name):
                shares.append((d.name, str(d), "no"))
for name, path, ro in shares:
    print(f"{name}|{path}|{ro}")
PYDISC
)"
    if [ -z "$SHARE_LIST" ]; then
        echo "  (No local share directories found on ${DC1_FQDN} to copy.)"
    else
        while IFS='|' read -r S_NAME S_PATH S_RO; do
            [ -n "$S_NAME" ] && [ -d "$S_PATH" ] || continue
            S_LOWER="$(printf '%s' "$S_NAME" | tr '[:upper:]' '[:lower:]')"
            if [ "$S_LOWER" = "users" ]; then
                DST_PATH="/srv/samba/users"
            elif [ "$S_LOWER" = "shared" ]; then
                DST_PATH="/srv/samba/shared"
            else
                DST_PATH="/srv/samba/shares/${S_NAME}"
            fi
            SRC_COUNT="$(find "$S_PATH" -type f 2>/dev/null | wc -l | tr -d ' ')"
            echo "  -> Copying [${S_NAME}] (${S_PATH} -> ${DST_PATH}, ${SRC_COUNT} files, read_only=${S_RO})..."
            # Step A: stage directory & stream tar by owner/group NAME (no --numeric-owner)
            # so UIDs remap cleanly from idmap_ldb (dc01) -> idmap_rid (files01).
            tar -C "$S_PATH" -cpf - . | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
                "set -e; _dst='${DST_PATH}'; _run_root() { if [ \"\$(id -u)\" -eq 0 ]; then \"\$@\"; else sudo -n \"\$@\"; fi; }; _run_root mkdir -p \"\$_dst\"; _run_root tar -C \"\$_dst\" -xpf -"
            # Step B: apply safe permissions, create custom share stanza if needed, and count files.
            FIX_SCRIPT="$(mktemp /tmp/fix_share_XXXXXX.sh)"
            chmod 0600 "$FIX_SCRIPT"
            cat > "$FIX_SCRIPT" << EOF_FIX
#!/usr/bin/env bash
set -euo pipefail
DST_PATH='${DST_PATH}'
S_NAME='${S_NAME}'
S_LOWER='${S_LOWER}'
S_RO='${S_RO}'
WORKGROUP='${WORKGROUP}'
if [ "\$S_LOWER" = "users" ]; then
    chown "root:Domain Users" "\$DST_PATH" 2>/dev/null || chgrp "Domain Users" "\$DST_PATH" 2>/dev/null || true
    chmod 1730 "\$DST_PATH"
    for d in "\$DST_PATH"/*; do
        [ -d "\$d" ] || continue
        u="\$(basename "\$d")"
        if id "\$u" >/dev/null 2>&1; then
            chown -R "\$u:Domain Users" "\$d" 2>/dev/null || chown -R "\$u" "\$d"
            chmod 0700 "\$d"
        fi
    done
elif [ "\$S_LOWER" = "shared" ]; then
    chgrp -R 'Domain Users' "\$DST_PATH" 2>/dev/null || true
    chmod 0770 "\$DST_PATH"
else
    chgrp -R 'Domain Users' "\$DST_PATH" 2>/dev/null || true
    if [ "\$S_RO" = "yes" ]; then
        chmod -R a+rX,o-w "\$DST_PATH"
    else
        chmod 0770 "\$DST_PATH"
    fi
    SAFE_NAME="\$(printf '%s' "\$S_NAME" | tr -cd 'A-Za-z0-9._-')"
    cat > "/etc/samba/shares.d/\${SAFE_NAME}.conf" << EOF_SH
[\${S_NAME}]
    path = \${DST_PATH}
    read only = \${S_RO}
    valid users = @"\${WORKGROUP}\\Domain Users"
EOF_SH
    cat /etc/samba/shares.d/*.conf > /etc/samba/shares.conf 2>/dev/null || true
    systemctl reload smbd >/dev/null 2>&1 || true
fi
find "\$DST_PATH" -type f 2>/dev/null | wc -l | tr -d ' '
EOF_FIX
            DST_COUNT="$( { printf '%s\n' "$SSH_PASS"; cat "$FIX_SCRIPT"; } | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
                "set -e; IFS= read -r _P; _S=\$(mktemp /tmp/fsfix_XXXXXX.sh); trap 'rm -f \$_S' EXIT; cat > \$_S; chmod 0700 \$_S; if [ \"\$(id -u)\" -eq 0 ]; then bash \$_S; elif [ -n \"\$_P\" ]; then printf '%s\n' \"\$_P\" | sudo -S -p '' bash \$_S; else sudo -n bash \$_S; fi" | tail -n 1 || echo "err")"
            rm -f "$FIX_SCRIPT"
            echo "     [${S_NAME}]: ${SRC_COUNT} -> ${DST_COUNT} files (source on ${DC1_HOST} untouched)"
        done <<< "$SHARE_LIST"
    fi
fi

echo "Shares ready:"
echo "  - //${TARGET_FQDN}/Users   (sticky per-user, mode 1730)"
echo "  - //${TARGET_FQDN}/Shared  (writable by Domain Users)"
echo "Manual step left:"
echo "  - Point GPO Shares / Folder Redirection in Cockpit (plasma-gpo) to these UNC/SMB paths."
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
