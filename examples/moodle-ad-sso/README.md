# Moodle 5.1 + PostgreSQL + Samba 4 AD Kerberos SSO (Example)

Reproducible companion script for deploying an on-premise **Moodle 5.1** classroom server on **Debian 13** alongside a `linux-ad-gpo` Samba 4 Active Directory domain:

- **PostgreSQL 17** backend + **Moove** (`MOODLE_501_STABLE`) theme
- **AD LDAPS** authentication (`userPrincipalName` mapped as email + `$CFG->noemailever = true` so students do **not** need personal external email accounts)
- **Zero-password Kerberos SPNEGO SSO** via `libapache2-mod-auth-gssapi` + Moodle `ntlmsso`
- **Automated browser trust** via the neutral `browser_kerberos_sso` GPO toggle in `linux-ad-gpo` (`plasma-gpo`)

## 1. Prepare AD DNS & Keytab on the Samba DC

Run once on your Samba 4 AD DC:

```bash
# 1. Dedicated LDAP read-only service user + HTTP SPN
sudo samba-tool user create svc-moodle 'StrongBindPass!' --random-password=no
sudo samba-tool spn add HTTP/moodle.ad.school.edu svc-moodle
sudo samba-tool domain exportkeytab /tmp/moodle-http.keytab --principal=HTTP/moodle.ad.school.edu

# 2. DNS A record pointing to the Moodle VM/server IP
sudo samba-tool dns add dc01.ad.school.edu ad.school.edu moodle A 10.10.0.20
```

Copy `/tmp/moodle-http.keytab` (and optionally `/var/lib/samba/private/tls/ca.pem`) to the Moodle Debian 13 host, then remove the temp copy from `/tmp`.

## 2. Run the Provisioning Script on the Moodle Host

```bash
chmod +x setup-moodle-ad-sso.sh
sudo ./setup-moodle-ad-sso.sh \
  --domain ad.school.edu \
  --dc-fqdn dc01.ad.school.edu \
  --dc-ip 10.10.0.10 \
  --moodle-fqdn moodle.ad.school.edu \
  --lan-subnet 10.10.0.0/24 \
  --bind-dn 'CN=svc-moodle,OU=Users,DC=ad,DC=school,DC=edu' \
  --bind-pass 'StrongBindPass!' \
  --keytab /root/moodle-http.keytab
```

## 3. Enable Browser Kerberos SSO in `linux-ad-gpo`

In Cockpit → **GPO Console (`plasma-gpo`)**, edit your workstation/student User GPO under **Browsers**:
- Enable **Enable domain Kerberos SSO (SPNEGO)** (`browser_kerberos_sso`)
- Leave **Kerberos SSO Domains** blank (automatically uses your joined AD domain, or list extra internal domains)

Students logged into AD workstations open `http://moodle.ad.school.edu` in Chrome, Chromium, or Firefox and enter straight into their courses without re-typing passwords.
