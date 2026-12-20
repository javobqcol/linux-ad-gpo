#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Example companion script (Debian 13): deploys Moodle 5.1 on PostgreSQL 17 +
# Moove theme + Samba 4 AD LDAPS (no student personal emails needed) +
# Apache Kerberos SPNEGO SSO (mod_auth_gssapi) + systemd cron timer.
set -euo pipefail

DOMAIN=""
DC_FQDN=""
DC_IP=""
MOODLE_FQDN=""
LAN_SUBNET="10.10.0.0/24"
BIND_DN=""
BIND_PASS=""
KEYTAB_SRC=""
CA_CERT_SRC=""
LANG_CODE="es"
FULLNAME="Aula Virtual"
SHORTNAME="Aula"
ADMIN_PASS=""
DB_PASS=""
MOODLE_BRANCH="MOODLE_501_STABLE"
MOOVE_BRANCH="MOODLE_501_STABLE"

usage() {
    cat <<'EOF'
Usage: setup-moodle-ad-sso.sh [OPTIONS]

Provision or update a Debian 13 Moodle 5.1 server on PostgreSQL 17 integrated
with Samba 4 Active Directory (LDAPS + Kerberos SPNEGO SSO + Moove theme).

Required options:
  --domain DOMAIN          AD DNS domain (e.g. ad.school.edu)
  --dc-fqdn FQDN           AD DC FQDN for LDAPS/KDC (e.g. dc01.ad.school.edu)
  --dc-ip IP               AD DC IPv4 for split DNS (e.g. 10.10.0.10)
  --moodle-fqdn FQDN       Moodle HTTP hostname (e.g. moodle.ad.school.edu)
  --bind-dn DN             LDAP service account DN
  --bind-pass PASSWORD     LDAP service account password
  --keytab PATH            HTTP/<moodle-fqdn> keytab exported from Samba AD

Optional:
  --lan-subnet CIDR        Client subnet for automatic SSO (default: 10.10.0.0/24)
  --ca-cert PATH           AD Samba CA certificate PEM (auto-fetched via openssl if omitted)
  --lang CODE              Moodle language pack (default: es)
  --fullname NAME          Site full name (default: "Aula Virtual")
  --shortname NAME         Site short name (default: "Aula")
  --admin-pass PASSWORD    Initial Moodle admin password (auto-generated if omitted)
  --db-pass PASSWORD       PostgreSQL moodleuser password (auto-generated if omitted)
  --moodle-branch BRANCH   Moodle git branch (default: MOODLE_501_STABLE)
  --moove-branch BRANCH    Moove theme git branch (default: MOODLE_501_STABLE)
  -h, --help               Show this help message and exit

Example:
  sudo ./setup-moodle-ad-sso.sh \
    --domain ad.qlman.internal \
    --dc-fqdn dc01.ad.qlman.internal \
    --dc-ip 10.10.0.10 \
    --moodle-fqdn moodle.ad.qlman.internal \
    --lan-subnet 10.10.0.0/24 \
    --bind-dn 'CN=svc-moodle,OU=Users,DC=ad,DC=qlman,DC=internal' \
    --bind-pass 'StrongBindPass!' \
    --keytab /root/moodle-http.keytab
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --domain) DOMAIN="$2"; shift 2 ;;
        --dc-fqdn) DC_FQDN="$2"; shift 2 ;;
        --dc-ip) DC_IP="$2"; shift 2 ;;
        --moodle-fqdn) MOODLE_FQDN="$2"; shift 2 ;;
        --lan-subnet) LAN_SUBNET="$2"; shift 2 ;;
        --bind-dn) BIND_DN="$2"; shift 2 ;;
        --bind-pass) BIND_PASS="$2"; shift 2 ;;
        --keytab) KEYTAB_SRC="$2"; shift 2 ;;
        --ca-cert) CA_CERT_SRC="$2"; shift 2 ;;
        --lang) LANG_CODE="$2"; shift 2 ;;
        --fullname) FULLNAME="$2"; shift 2 ;;
        --shortname) SHORTNAME="$2"; shift 2 ;;
        --admin-pass) ADMIN_PASS="$2"; shift 2 ;;
        --db-pass) DB_PASS="$2"; shift 2 ;;
        --moodle-branch) MOODLE_BRANCH="$2"; shift 2 ;;
        --moove-branch) MOOVE_BRANCH="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "Error: run this script as root (sudo)." >&2
    exit 1
fi

for req_var in DOMAIN DC_FQDN DC_IP MOODLE_FQDN BIND_DN BIND_PASS KEYTAB_SRC; do
    if [ -z "${!req_var}" ]; then
        echo "Error: missing required argument for ${req_var}." >&2
        usage >&2
        exit 1
    fi
done

if [ ! -r "$KEYTAB_SRC" ]; then
    echo "Error: keytab not readable at $KEYTAB_SRC" >&2
    exit 1
fi

REALM=$(printf '%s' "$DOMAIN" | tr '[:lower:]' '[:upper:]')
BASE_DN="DC=$(printf '%s' "$DOMAIN" | sed 's/\./,DC=/g')"
USERS_CTX="OU=Users,${BASE_DN}"
[ -z "$ADMIN_PASS" ] && ADMIN_PASS=$(openssl rand -base64 18 | tr -dc 'A-Za-z0-9' | head -c 16)
[ -z "$DB_PASS" ] && DB_PASS=$(openssl rand -base64 18 | tr -dc 'A-Za-z0-9' | head -c 18)

echo "[1/7] Installing PostgreSQL 17, Apache2, PHP 8.4, and GSSAPI packages..."
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y \
    postgresql apache2 git curl unzip openssl ldap-utils krb5-user libapache2-mod-auth-gssapi \
    php8.4 libapache2-mod-php8.4 php8.4-cli php8.4-common php8.4-pgsql \
    php8.4-curl php8.4-gd php8.4-intl php8.4-ldap php8.4-mbstring \
    php8.4-opcache php8.4-soap php8.4-xml php8.4-zip

echo "[2/7] Configuring split AD DNS, Kerberos client, and Samba AD CA..."
install -d -m 0755 /etc/systemd/resolved.conf.d
cat > /etc/systemd/resolved.conf.d/10-ad-dns.conf <<EOF
[Resolve]
DNS=${DC_IP}
Domains=~${DOMAIN}
EOF
systemctl restart systemd-resolved

cat > /etc/krb5.conf <<EOF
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
EOF
chmod 0644 /etc/krb5.conf

install -d -m 0755 /etc/ldap /usr/local/share/ca-certificates
if [ -n "$CA_CERT_SRC" ] && [ -r "$CA_CERT_SRC" ]; then
    cp -f "$CA_CERT_SRC" /etc/ldap/samba-ca.pem
else
    # Capture root/self-signed DC LDAPS certificate chain when CA file is not supplied
    openssl s_client -showcerts -connect "${DC_IP}:636" -servername "$DC_FQDN" </dev/null 2>/dev/null \
        | awk '/BEGIN CERTIFICATE/,/END CERTIFICATE/{print}' > /etc/ldap/samba-ca.pem
fi
cp -f /etc/ldap/samba-ca.pem /usr/local/share/ca-certificates/samba-ad-ca.crt
update-ca-certificates >/dev/null
cat > /etc/ldap/ldap.conf <<'EOF'
TLS_CACERT /etc/ldap/samba-ca.pem
TLS_REQCERT demand
EOF

echo "[3/7] Ensuring PostgreSQL moodle database exists..."
systemctl enable --now postgresql
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='moodleuser'" | grep -q 1; then
    sudo -u postgres psql -c "CREATE ROLE moodleuser WITH LOGIN PASSWORD '${DB_PASS}';"
fi
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='moodle'" | grep -q 1; then
    sudo -u postgres psql -c "CREATE DATABASE moodle WITH OWNER moodleuser ENCODING 'UTF8';"
fi

echo "[4/7] Fetching Moodle (${MOODLE_BRANCH}) and Moove theme (${MOOVE_BRANCH})..."
if [ ! -d /var/www/moodle/.git ]; then
    rm -rf /var/www/moodle
    git clone --depth 1 --branch "$MOODLE_BRANCH" https://github.com/moodle/moodle.git /var/www/moodle
fi
if [ ! -d /var/www/moodle/public/theme/moove ]; then
    git clone --depth 1 --branch "$MOOVE_BRANCH" https://github.com/willianmano/moodle-theme_moove.git /var/www/moodle/public/theme/moove
    rm -rf /var/www/moodle/public/theme/moove/.git
fi
install -d -m 0770 -o www-data -g www-data /var/moodledata
chown -R www-data:www-data /var/www/moodle

echo "[5/7] Configuring PHP 8.4 limits, Apache SPNEGO SSO, and systemd cron..."
PHP_INI="/etc/php/8.4/apache2/conf.d/99-moodle.ini"
cat > "$PHP_INI" <<'EOF'
max_input_vars = 5000
upload_max_filesize = 64M
post_max_size = 64M
memory_limit = 256M
EOF

install -m 0640 -o root -g www-data "$KEYTAB_SRC" /etc/apache2/http.keytab
a2enmod rewrite auth_gssapi >/dev/null
a2dissite 000-default >/dev/null 2>&1 || true

TLS_CERT="${TLS_CERT:-/etc/ssl/certs/moodle.crt}"
TLS_KEY="${TLS_KEY:-/etc/ssl/private/moodle.key}"
USE_HTTPS=0
if [ -f "$TLS_CERT" ] && [ -f "$TLS_KEY" ]; then
    USE_HTTPS=1
    a2enmod ssl >/dev/null
fi

if [ "$USE_HTTPS" = "1" ]; then
cat > /etc/apache2/sites-available/moodle.conf <<EOF
<VirtualHost *:80>
    ServerName ${MOODLE_FQDN}
    Redirect permanent / https://${MOODLE_FQDN}/
</VirtualHost>

<VirtualHost *:443>
    ServerName ${MOODLE_FQDN}
    DocumentRoot /var/www/moodle/public
    SSLEngine on
    SSLCertificateFile ${TLS_CERT}
    SSLCertificateKeyFile ${TLS_KEY}
    <Directory /var/www/moodle/public>
        Options FollowSymLinks
        AllowOverride All
        Require all granted
    </Directory>
    <Location /auth/ldap/ntlmsso_magic.php>
        AuthType GSSAPI
        AuthName "AD Kerberos SSO"
        GssapiCredStore keytab:/etc/apache2/http.keytab
        GssapiLocalName On
        GssapiBasicAuth Off
        Require valid-user
    </Location>
    ErrorLog \${APACHE_LOG_DIR}/moodle-error.log
    CustomLog \${APACHE_LOG_DIR}/moodle-access.log combined
</VirtualHost>
EOF
else
cat > /etc/apache2/sites-available/moodle.conf <<EOF
<VirtualHost *:80>
    ServerName ${MOODLE_FQDN}
    DocumentRoot /var/www/moodle/public
    <Directory /var/www/moodle/public>
        Options FollowSymLinks
        AllowOverride All
        Require all granted
    </Directory>
    <Location /auth/ldap/ntlmsso_magic.php>
        AuthType GSSAPI
        AuthName "AD Kerberos SSO"
        GssapiCredStore keytab:/etc/apache2/http.keytab
        GssapiLocalName On
        GssapiBasicAuth Off
        Require valid-user
    </Location>
    ErrorLog \${APACHE_LOG_DIR}/moodle-error.log
    CustomLog \${APACHE_LOG_DIR}/moodle-access.log combined
</VirtualHost>
EOF
fi
a2ensite moodle >/dev/null
apache2ctl configtest
systemctl restart apache2

echo "[6/7] Installing/updating Moodle config, AD LDAPS, SSO, and Moove..."
MOODLE_SCHEME="http"
[ "$USE_HTTPS" = "1" ] && MOODLE_SCHEME="https"
if [ ! -f /var/www/moodle/config.php ]; then
    sudo -u www-data php /var/www/moodle/admin/cli/install.php \
        --non-interactive --agree-license --lang="$LANG_CODE" \
        --wwwroot="${MOODLE_SCHEME}://${MOODLE_FQDN}" \
        --dataroot="/var/moodledata" \
        --dbtype=pgsql --dbhost=localhost --dbname=moodle \
        --dbuser=moodleuser --dbpass="$DB_PASS" \
        --fullname="$FULLNAME" \
        --shortname="$SHORTNAME" \
        --adminuser=admin --adminpass="$ADMIN_PASS" \
        --adminemail="admin@${DOMAIN}"
    chown www-data:www-data /var/www/moodle/config.php
    chmod 0640 /var/www/moodle/config.php
fi

if ! grep -q "noemailever" /var/www/moodle/config.php; then
    sudo -u www-data python3 - <<'PYEOF'
p = "/var/www/moodle/config.php"
txt = open(p, "r", encoding="utf-8").read()
needle = "require_once(__DIR__ . '/lib/setup.php');"
txt = txt.replace(needle, "$CFG->noemailever = true;\n\n" + needle, 1)
open(p, "w", encoding="utf-8").write(txt)
PYEOF
fi

CFG="sudo -u www-data php /var/www/moodle/admin/cli/cfg.php"
$CFG --name=auth --set=ldap
$CFG --name=theme --set=moove
$CFG --component=auth_ldap --name=host_url --set="ldaps://${DC_FQDN}:636"
$CFG --component=auth_ldap --name=ldap_version --set=3
$CFG --component=auth_ldap --name=user_type --set=ad
$CFG --component=auth_ldap --name=bind_dn --set="$BIND_DN"
$CFG --component=auth_ldap --name=bind_pw --set="$BIND_PASS"
$CFG --component=auth_ldap --name=contexts --set="$USERS_CTX"
$CFG --component=auth_ldap --name=search_sub --set=1
$CFG --component=auth_ldap --name=user_attribute --set=sAMAccountName
$CFG --component=auth_ldap --name=objectclass --set='(&(objectClass=user)(!(objectClass=computer)))'
$CFG --component=auth_ldap --name=field_map_firstname --set=givenName
$CFG --component=auth_ldap --name=field_map_lastname --set=sn
$CFG --component=auth_ldap --name=field_map_email --set=userPrincipalName
$CFG --component=auth_ldap --name=field_updatelocal_firstname --set=onlogin
$CFG --component=auth_ldap --name=field_updatelocal_lastname --set=onlogin
$CFG --component=auth_ldap --name=field_updatelocal_email --set=onlogin
$CFG --component=auth_ldap --name=field_lock_email --set=locked
$CFG --component=auth_ldap --name=ntlmsso_enabled --set=1
$CFG --component=auth_ldap --name=ntlmsso_subnet --set="$LAN_SUBNET"
$CFG --component=auth_ldap --name=ntlmsso_type --set=ntlm
$CFG --component=auth_ldap --name=ntlmsso_remoteuserformat --set='%username%'
$CFG --component=auth_ldap --name=ntlmsso_ie_fastpath --set=0

echo "[7/7] Configuring systemd cron timer and syncing initial AD users..."
cat > /etc/systemd/system/moodle-cron.service <<'EOF'
[Unit]
Description=Moodle scheduled cron

[Service]
Type=oneshot
User=www-data
ExecStart=/usr/bin/php /var/www/moodle/admin/cli/cron.php
EOF
cat > /etc/systemd/system/moodle-cron.timer <<'EOF'
[Unit]
Description=Run Moodle cron every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now moodle-cron.timer

SYNC_BIN="/var/www/moodle/public/auth/ldap/cli/sync_users.php"
[ -f "$SYNC_BIN" ] || SYNC_BIN="/var/www/moodle/auth/ldap/cli/sync_users.php"
sudo -u www-data php "$SYNC_BIN" || true
sudo -u postgres psql -d moodle -c "UPDATE mdl_user SET email = username || '@${DOMAIN}', emailstop = 1 WHERE auth = 'ldap' AND (email IS NULL OR email = '');"
sudo -u postgres psql -d moodle -c "UPDATE mdl_user SET lastname = 'Estudiante' WHERE auth = 'ldap' AND (lastname IS NULL OR lastname = '') AND username != 'svc-moodle';"
sudo -u www-data php /var/www/moodle/admin/cli/adhoc_task.php --execute >/dev/null 2>&1 || true
sudo -u www-data php /var/www/moodle/admin/cli/purge_caches.php

echo ""
echo "✔ Moodle 5.1 + PostgreSQL 17 + Moove + AD LDAPS + Kerberos SSO ready!"
echo "  URL:         http://${MOODLE_FQDN}"
echo "  Admin user:  admin / ${ADMIN_PASS}"
echo "  Next: enable 'Enable domain Kerberos SSO (SPNEGO)' in Cockpit plasma-gpo."
