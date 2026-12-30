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
    echo "  4. Enable samba-ad-dc.service & install 10-min SYSVOL + control-plane rsync timer"
    echo "  5. Install Cockpit (:9090) & standby linux-ad-gpo-api (:8760, disabled until failover)"
    echo "  6. Issue replica TLS cert signed by domain CA & verify DRS replication"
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
apt-get install -y -qq samba krb5-user winbind libnss-winbind libpam-winbind smbclient chrony rsync dnsutils attr cockpit python3 python3-pil openssl git ldb-tools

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
SSH_CMD='ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new'
rsync -XAavz --delete-after -e "\$SSH_CMD" \
    root@\${DC1_IP}:/var/lib/samba/sysvol/ /var/lib/samba/sysvol/
samba-tool ntacl sysvolreset >/dev/null 2>&1 || true

# Pull control-plane state for standby failover (preserve local server.conf & replica TLS cert/key)
mkdir -p /etc/linux-ad-gpo /var/lib/linux-ad-gpo
rsync -avz --exclude 'server.conf' --exclude 'pki/server.crt' --exclude 'pki/server.key' \
    -e "\$SSH_CMD" root@\${DC1_IP}:/etc/linux-ad-gpo/ /etc/linux-ad-gpo/ || true
rsync -avz -e "\$SSH_CMD" root@\${DC1_IP}:/var/lib/linux-ad-gpo/ /var/lib/linux-ad-gpo/ || true

# Pull optional paths declared by extensions via Contract v1 backup-include.d/*.list (100% neutral)
if [ -d /etc/linux-ad-gpo/backup-include.d ]; then
    for listf in /etc/linux-ad-gpo/backup-include.d/*.list; do
        [ -r "\$listf" ] || continue
        while IFS= read -r inc_path; do
            inc_path="\${inc_path%%#*}"
            inc_path="\$(printf '%s' "\$inc_path" | xargs)"
            [ -n "\$inc_path" ] && [ "\${inc_path#/}" != "\$inc_path" ] || continue
            mkdir -p "\$(dirname "\$inc_path")"
            rsync -avz -e "\$SSH_CMD" "root@\${DC1_IP}:\${inc_path}" "\$(dirname "\$inc_path")/" >/dev/null 2>&1 || true
        done < "\$listf"
    done
fi
EOF_SYNC
chmod 0755 /usr/local/bin/linux-ad-gpo-sysvol-sync

# Prepare standby control-plane group & systemd unit (kept DISABLED until failover)
getent group linux-ad-gpo >/dev/null 2>&1 || groupadd --system linux-ad-gpo
cat > /etc/systemd/system/linux-ad-gpo-api.service << 'EOF_API'
[Unit]
Description=linux-ad-gpo Core GPO & Directory REST API (Standby on Replica DC)
After=network-online.target samba-ad-dc.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/linux-ad-gpo
Environment=PYTHONPATH=/opt/linux-ad-gpo
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m server.api.server --config /etc/linux-ad-gpo/server.conf
Restart=on-failure
RestartSec=3
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
EOF_API
systemctl disable linux-ad-gpo-api.service >/dev/null 2>&1 || true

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

# Auto-authorize dc02's SYSVOL sync pubkey on dc01 and trigger initial SYSVOL + control-plane sync
REPLICA_PUBKEY="$(awk '/^PUBKEY_FOR_DC1: /{sub(/^PUBKEY_FOR_DC1: /,""); print; exit}' "$RUN_LOG" || true)"
if [ -n "$REPLICA_PUBKEY" ]; then
    install -d -m 0700 /root/.ssh
    touch /root/.ssh/authorized_keys
    chmod 0600 /root/.ssh/authorized_keys
    grep -qF "$REPLICA_PUBKEY" /root/.ssh/authorized_keys || printf '%s\n' "$REPLICA_PUBKEY" >> /root/.ssh/authorized_keys

    echo "==> Staging standby control plane (API + Cockpit plugins) on ${TARGET_HOST}..."
    tar -C / -cpf - \
        opt/linux-ad-gpo \
        usr/share/cockpit/ad-directory \
        usr/share/cockpit/plasma-gpo \
        $( [ -d /usr/share/cockpit/server-ops ] && printf 'usr/share/cockpit/server-ops' ) \
        $(find /usr/local/bin -maxdepth 1 -name 'linux-ad-gpo-*' -printf '%P ' | sed 's|\([^ ]*\)|usr/local/bin/\1|g') \
        2>/dev/null | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
        "set -e; _r() { if [ \"\$(id -u)\" -eq 0 ]; then \"\$@\"; else sudo -n \"\$@\"; fi; }; _r tar -C / -xpf -" || true

    echo "==> Authorized sync key on ${DC1_FQDN}; running initial SYSVOL + config sync & issuing replica TLS cert..."
    POST_SYNC="$(mktemp /tmp/rep_post_XXXXXX.sh)"
    chmod 0600 "$POST_SYNC"
    cat > "$POST_SYNC" << EOF_POST
#!/usr/bin/env bash
set -euo pipefail
systemctl enable --now linux-ad-gpo-sysvol-sync.timer
systemctl start linux-ad-gpo-sysvol-sync.service

# Write replica-specific server.conf (preserves standby role until explicit failover)
if [ -f /etc/linux-ad-gpo/server.conf ]; then
    cp -a /etc/linux-ad-gpo/server.conf /etc/linux-ad-gpo/server.conf.bak
fi
cat > /etc/linux-ad-gpo/server.conf << EOF_RCONF
CONTRACT_VERSION="1.0"
ORG_NAME="${ORG_NAME:-${DOMAIN}}"
DOMAIN="${DOMAIN}"
REALM="${REALM}"
WORKGROUP="${WORKGROUP:-}"
DC_HOSTNAME="${TARGET_HOST}"
DC_ROLE="replica"
DC_SERVERS="${TARGET_FQDN} ${DC1_FQDN}"
SERVER_IP="${TARGET_IP}"
GPO_API_BIND="0.0.0.0"
GPO_API_PORT="${GPO_API_PORT:-8760}"
GPO_API_TLS="${GPO_API_TLS:-1}"
GPO_API_REQUIRE_TOKEN="1"
EOF_RCONF
chown root:linux-ad-gpo /etc/linux-ad-gpo/server.conf 2>/dev/null || true
chmod 0640 /etc/linux-ad-gpo/server.conf

# Issue replica TLS cert signed by pulled internal CA so :9090 and standby :8760 validate cleanly
if [ -f /etc/linux-ad-gpo/pki/ca.pem ] && [ -f /etc/linux-ad-gpo/pki/ca.key ]; then
    EXT=\$(mktemp); CSR=\$(mktemp)
    cat > "\$EXT" << EOF_REXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:${TARGET_FQDN},DNS:${TARGET_HOST},DNS:localhost,IP:${TARGET_IP},IP:127.0.0.1
EOF_REXT
    openssl req -new -newkey rsa:2048 -nodes \
        -keyout /etc/linux-ad-gpo/pki/server.key -out "\$CSR" \
        -subj "/CN=${TARGET_FQDN}" >/dev/null 2>&1
    openssl x509 -req -in "\$CSR" -CA /etc/linux-ad-gpo/pki/ca.pem -CAkey /etc/linux-ad-gpo/pki/ca.key \
        -CAcreateserial -out /etc/linux-ad-gpo/pki/server.crt -days 825 -sha256 -extfile "\$EXT" >/dev/null 2>&1
    rm -f "\$EXT" "\$CSR"
    chown root:linux-ad-gpo /etc/linux-ad-gpo/pki/server.key /etc/linux-ad-gpo/pki/server.crt 2>/dev/null || true
    chmod 0640 /etc/linux-ad-gpo/pki/server.key
    chmod 0644 /etc/linux-ad-gpo/pki/server.crt
    mkdir -p /etc/cockpit/ws-certs.d
    install -m 0644 -o root -g root /etc/linux-ad-gpo/pki/server.crt /etc/cockpit/ws-certs.d/50-linux-ad-gpo.cert
    install -m 0600 -o root -g root /etc/linux-ad-gpo/pki/server.key /etc/cockpit/ws-certs.d/50-linux-ad-gpo.key
fi

systemctl enable --now cockpit.socket >/dev/null 2>&1 || true
systemctl try-restart cockpit.service >/dev/null 2>&1 || true
systemctl daemon-reload
systemctl disable --now linux-ad-gpo-api.service >/dev/null 2>&1 || true
EOF_POST
    { printf '%s\n' "$SSH_PASS"; cat "$POST_SYNC"; } | _run_ssh -T "${SSH_USER}@${TARGET_IP}" \
        "set -e; IFS= read -r _P; _S=\$(mktemp /tmp/reppost_XXXXXX.sh); trap 'rm -f \$_S' EXIT; cat > \$_S; chmod 0700 \$_S; if [ \"\$(id -u)\" -eq 0 ]; then bash \$_S; elif [ -n \"\$_P\" ]; then printf '%s\n' \"\$_P\" | sudo -S -p '' bash \$_S; else sudo -n bash \$_S; fi"
    rm -f "$POST_SYNC"
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "✔ Replica DC ${TARGET_FQDN} (${TARGET_IP}) joined & SYSVOL + standby control plane ready!"
echo "  - Cockpit standby: https://${TARGET_IP}:9090"
echo "  - GPO API standby: disabled until failover (prevents split-brain)"
echo "Only manual step left:"
echo "  1. Add ${TARGET_IP} as SECONDARY DNS in your DHCP server / router."
echo "Emergency note (only if ${DC1_HOST} dies permanently):"
echo "  - Open https://${TARGET_IP}:9090 (Server Ops) -> Promote Standby DC, or run:"
echo "    sudo samba-tool fsmo seize --force && sudo systemctl enable --now linux-ad-gpo-api"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
