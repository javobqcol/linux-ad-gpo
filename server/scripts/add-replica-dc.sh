#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# linux-ad-gpo — Post-install Samba 4 AD secondary (replica) DC provisioner.
#
# Run from the PRIMARY DC (dc01) targeting a clean Debian 13 host with a STATIC IP.
# Replicates AD users, groups, OUs, computers, and DNS automatically via Samba DRS,
# and installs a SYSVOL/config rsync pull timer on dc02.

set -euo pipefail

CONF_FILE="${LINUX_AD_GPO_CONF:-/etc/linux-ad-gpo/server.conf}"
TARGET_IP=""
TARGET_HOST=""
SSH_USER="admin"
AD_USER="Administrator"
SSH_PASS="${SSH_PASS:-}"
AD_PASS="${AD_PASS:-}"
DO_DRY_RUN=0

if [ -r "$CONF_FILE" ]; then
    # shellcheck source=/dev/null
    source "$CONF_FILE"
fi
DOMAIN="${DOMAIN:-}"
REALM="${REALM:-}"
DC1_IP="${SERVER_IP:-}"
DC1_HOST="${DC_HOSTNAME:-dc01}"
DNS_FWD="$(awk -F= '/^[[:space:]]*dns forwarder/{gsub(/^[[:space:]]+|[[:space:]]+$/,"",$2); print $2; exit}' /etc/samba/smb.conf 2>/dev/null || true)"
DNS_FWD="${DNS_FWD:-1.1.1.1}"

usage() {
    cat << 'EOF_USAGE'
Usage: sudo linux-ad-gpo-add-replica --host <STATIC_IP> --hostname <dc02> [options]

Provision a clean Debian 13 server (with a static IP) as a secondary Samba 4 AD DC
replicating from this primary DC.

Options:
  --host <IP>        Static IP address of the new replica server (required)
  --hostname <name>  Short hostname for the replica (e.g. dc02) (required)
  --ssh-user <user>  SSH user with sudo on the replica (default: admin)
  --ad-user <user>   AD Domain Admin account (default: Administrator)
  --dry-run          Print the provisioning plan without touching the remote host
  -h, --help         Show this help and exit

Requirements on the target machine:
  - Fresh Debian 13 installation with a STATIC IP address
  - OpenSSH server running and reachable from dc01
  - NTP/clock roughly synchronized with dc01
EOF_USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --host) TARGET_IP="$2"; shift 2 ;;
        --hostname) TARGET_HOST="$2"; shift 2 ;;
        --ssh-user) SSH_USER="$2"; shift 2 ;;
        --ad-user) AD_USER="$2"; shift 2 ;;
        --dry-run) DO_DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done

[ -n "$TARGET_IP" ] && [ -n "$TARGET_HOST" ] || { usage >&2; exit 1; }
[ -n "$DOMAIN" ] && [ -n "$REALM" ] && [ -n "$DC1_IP" ] || {
    echo "ERROR: Missing DOMAIN/REALM/SERVER_IP in ${CONF_FILE}. Run on primary DC." >&2
    exit 1
}

TARGET_HOST="$(printf '%s' "$TARGET_HOST" | tr '[:upper:]' '[:lower:]')"
TARGET_FQDN="${TARGET_HOST}.${DOMAIN}"
DC1_FQDN="${DC1_HOST}.${DOMAIN}"

if [ "$DO_DRY_RUN" = "1" ]; then
    echo "=== Dry run: Add Replica DC ==="
    echo "  Primary DC:   ${DC1_FQDN} (${DC1_IP})"
    echo "  Replica DC:   ${TARGET_FQDN} (${TARGET_IP})"
    echo "  Domain/Realm: ${DOMAIN} / ${REALM}"
    echo "  SSH user:     ${SSH_USER}"
    echo "  AD user:      ${AD_USER}"
    echo "Steps that would run on ${TARGET_IP}:"
    echo "  1. Set hostname=${TARGET_FQDN} and /etc/hosts entry"
    echo "  2. Install samba, krb5-user, chrony, rsync, dnsutils, attr"
    echo "  3. Join ${DOMAIN} as DC (--dns-backend=SAMBA_INTERNAL)"
    echo "  4. Enable samba-ad-dc.service & install 10-min SYSVOL rsync timer"
    echo "  5. Verify DRS replication with 'samba-tool drs showrepl'"
    echo "Manual step after finish:"
    echo "  - Add ${TARGET_IP} as secondary DNS in your DHCP server / router."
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

REMOTE_SCRIPT="$(mktemp /tmp/add_replica_dc_XXXXXX.sh)"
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
DOMAIN='${DOMAIN}'
REALM='${REALM}'
AD_USER='${AD_USER}'

IFS= read -r AD_PASS

echo "==> [1/6] Setting hostname & /etc/hosts..."
hostnamectl set-hostname "\${TARGET_FQDN}"
sed -i "/[[:space:]]\${TARGET_HOST}\(\$\|[[:space:]]\)/d; /[[:space:]]\${TARGET_FQDN}\(\$\|[[:space:]]\)/d" /etc/hosts
printf '%s %s %s\n' "\${TARGET_IP}" "\${TARGET_FQDN}" "\${TARGET_HOST}" >> /etc/hosts
grep -q "\${DC1_FQDN}" /etc/hosts || printf '%s %s %s\n' "\${DC1_IP}" "\${DC1_FQDN}" "${DC1_HOST}" >> /etc/hosts

echo "==> [2/6] Disabling systemd-resolved & pointing temporary DNS to primary DC (\${DC1_IP})..."
systemctl disable --now systemd-resolved >/dev/null 2>&1 || true
rm -f /etc/resolv.conf
printf 'search %s\nnameserver %s\n' "\${DOMAIN}" "\${DC1_IP}" > /etc/resolv.conf

echo "==> [3/6] Installing Samba 4 AD, Kerberos, chrony, and rsync..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq samba krb5-user winbind libnss-winbind libpam-winbind smbclient chrony rsync dnsutils attr

systemctl disable --now smbd nmbd winbind >/dev/null 2>&1 || true
systemctl enable --now chrony >/dev/null 2>&1 || true
[ -f /etc/samba/smb.conf ] && mv -f /etc/samba/smb.conf "/etc/samba/smb.conf.orig.\$(date +%s)"

echo "==> [4/6] Writing /etc/krb5.conf & joining \${DOMAIN} as replica DC..."
cat > /etc/krb5.conf << EOF_KRB
[libdefaults]
    default_realm = \${REALM}
    dns_lookup_realm = false
    dns_lookup_kdc = true
EOF_KRB

samba-tool domain join "\${DOMAIN}" DC \
    -U "\${AD_USER}%\${AD_PASS}" \
    --dns-backend=SAMBA_INTERNAL \
    --option='idmap_ldb:use rfc2307 = yes'
unset AD_PASS

# Inherit primary DC's dns forwarder so external internet DNS works on dc02 immediately
if ! grep -qi '^[[:space:]]*dns forwarder' /etc/samba/smb.conf; then
    sed -i "/^\[global\]/a \        dns forwarder = ${DNS_FWD}" /etc/samba/smb.conf
fi

printf 'search %s\nnameserver 127.0.0.1\nnameserver %s\n' "\${DOMAIN}" "\${DC1_IP}" > /etc/resolv.conf

echo "==> [5/6] Starting samba-ad-dc.service & staging SYSVOL rsync timer..."
systemctl unmask samba-ad-dc >/dev/null 2>&1 || true
systemctl enable --now samba-ad-dc.service
sleep 3

install -d -m 0700 /root/.ssh
[ -f /root/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f /root/.ssh/id_ed25519 -C "sysvol-sync@\${TARGET_HOST}"

cat > /usr/local/bin/linux-ad-gpo-sysvol-sync << EOF_SYNC
#!/usr/bin/env bash
set -euo pipefail
rsync -XAavz --delete-after -e 'ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new' \
    root@\${DC1_IP}:/var/lib/samba/sysvol/ /var/lib/samba/sysvol/
samba-tool ntacl sysvolreset >/dev/null 2>&1 || true
EOF_SYNC
chmod 0755 /usr/local/bin/linux-ad-gpo-sysvol-sync

cat > /etc/systemd/system/linux-ad-gpo-sysvol-sync.service << 'EOF_SSVC'
[Unit]
Description=Sync SYSVOL from Primary DC
After=network-online.target samba-ad-dc.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/linux-ad-gpo-sysvol-sync
EOF_SSVC

cat > /etc/systemd/system/linux-ad-gpo-sysvol-sync.timer << 'EOF_STMR'
[Unit]
Description=Periodic SYSVOL Sync from Primary DC (every 10 min)

[Timer]
OnBootSec=2m
OnUnitActiveSec=10m
Persistent=true

[Install]
WantedBy=timers.target
EOF_STMR
systemctl daemon-reload
systemctl enable linux-ad-gpo-sysvol-sync.timer >/dev/null 2>&1 || true

echo "==> [6/6] Checking AD DRS replication..."
samba-tool drs showrepl | head -n 30 || true
echo ""
echo "PUBKEY_FOR_DC1: \$(cat /root/.ssh/id_ed25519.pub)"
EOF_REM

echo "==> Ensuring rsync is installed on primary DC (${DC1_FQDN})..."
if ! command -v rsync >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq rsync >/dev/null
fi

echo "==> Provisioning replica DC ${TARGET_FQDN} (${TARGET_IP})..."
RUN_LOG="$(mktemp /tmp/add_replica_log_XXXXXX.txt)"
trap 'rm -f "$REMOTE_SCRIPT" "$RUN_LOG"' EXIT
{
    printf '%s\n' "$SSH_PASS"
    printf '%s\n' "$AD_PASS"
    cat "$REMOTE_SCRIPT"
} | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
    "set -e; IFS= read -r _P; IFS= read -r _ADP; _S=\$(mktemp /tmp/rep_XXXXXX.sh); trap 'rm -f \$_S' EXIT; cat > \$_S; chmod 0700 \$_S; if [ \"\$(id -u)\" -eq 0 ]; then printf '%s\n' \"\$_ADP\" | bash \$_S; elif [ -n \"\$_P\" ]; then printf '%s\n' \"\$_P\" | sudo -S -p '' env ADP=\"\$_ADP\" bash -c 'printf \"%s\n\" \"\$ADP\" | bash \"\$1\"' _ \$_S; else printf '%s\n' \"\$_ADP\" | sudo -n bash \$_S; fi" \
    | tee "$RUN_LOG"

# Auto-authorize dc02's SYSVOL sync pubkey on dc01 and trigger initial SYSVOL sync
REPLICA_PUBKEY="$(awk '/^PUBKEY_FOR_DC1: /{sub(/^PUBKEY_FOR_DC1: /,""); print; exit}' "$RUN_LOG" || true)"
if [ -n "$REPLICA_PUBKEY" ]; then
    install -d -m 0700 /root/.ssh
    touch /root/.ssh/authorized_keys
    chmod 0600 /root/.ssh/authorized_keys
    grep -qF "$REPLICA_PUBKEY" /root/.ssh/authorized_keys || printf '%s\n' "$REPLICA_PUBKEY" >> /root/.ssh/authorized_keys
    echo "==> Authorized SYSVOL sync key on ${DC1_FQDN}; starting initial sync on ${TARGET_HOST}..."
    printf '%s\n' "$SSH_PASS" | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
        "set -e; IFS= read -r _P; if [ \"\$(id -u)\" -eq 0 ]; then systemctl enable --now linux-ad-gpo-sysvol-sync.timer && systemctl start linux-ad-gpo-sysvol-sync.service; elif [ -n \"\$_P\" ]; then printf '%s\n' \"\$_P\" | sudo -S -p '' sh -c 'systemctl enable --now linux-ad-gpo-sysvol-sync.timer && systemctl start linux-ad-gpo-sysvol-sync.service'; else sudo -n sh -c 'systemctl enable --now linux-ad-gpo-sysvol-sync.timer && systemctl start linux-ad-gpo-sysvol-sync.service'; fi"
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "✔ Replica DC ${TARGET_FQDN} (${TARGET_IP}) joined & SYSVOL synced!"
echo "Only manual step left:"
echo "  1. Add ${TARGET_IP} as SECONDARY DNS in your DHCP server / router."
echo "Emergency note (only if ${DC1_HOST} dies permanently):"
echo "  - On ${TARGET_HOST}, run: sudo samba-tool fsmo seize --force"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
