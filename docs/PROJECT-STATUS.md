# Project Status — `linux-ad-gpo`

> **Purpose:** Single source of truth for resuming work seamlessly across machines (desktop ↔ laptop). Update this file at the end of every milestone or session.

- **Last updated:** 2026-12-07
- **Active milestone:** Hito 2 — Debian 13 Server Installer, Samba 4 AD DC, Internal CA/HTTPS, Cockpit `ad-directory` & `plasma-gpo` (i18n EN/ES), `token-ctl.sh`, and `load-demo-data.sh` (**completed & locally verified, ready for VM test on `v2-dc01` `10.10.0.10`**)
- **Next agreed milestone:** Test Hito 2 live on `v2-dc01` (`10.10.0.10`), then Hito 3 — Multi-distro client (`client/deploy.sh` + modular `client/agent/` with `*.d/` hooks + async Flatpak GPO)

---

## Roadmap & Progress

| Milestone | Scope | Status |
|---|---|---|
| **Hito 0** | Governance, Git continuity (`AGENTS.md`, `PROJECT-STATUS.md`, `ADR-001`), normative `CONTRACT-V1.md`, `LICENSE`, starter CI | **Done** (`2999103`) |
| **Hito 1** | `server/api/`: DN/OU-aware GPO engine, `/api/v1/*` REST server, scoped `tokens.d/`, JSONL `audit.jsonl`, `extensions.d/`, inventory, wallpapers + 16 unit/integration tests | **Done** (`8508ef0`) |
| **VM Lab** | `tools/vm-lab/`: `lab-dc01.sh` (Debian 13 cloud-init, single NIC `10.10.0.10` behind libvirt NAT+DHCP router `10.10.0.1`, Btrfs `+C` NoCOW, snapshots) & `lab-client.sh` + enterprise README (KVM/VirtualBox/VMware) | **Done** (`fb966ad`) |
| **Hito 2** | `server/`: Debian 13 installer (`install.sh` EN/ES + regional auto-detect), `01-samba-ad.sh`, `02-gpo-api.sh` (CA/HTTPS `:8760` + `tokens.d/` + logrotate), `03-cockpit-plugins.sh` (`ad-directory` & `plasma-gpo` EN/ES + Flatpak GPO + Extensions view), `token-ctl.sh`, `load-demo-data.sh` (`--clean`), `examples/ou-templates/` | **Done** (verified: 21/21 tests) |
| **Hito 3** | `client/`: Multi-distro `deploy.sh` (Arch/Fedora/Debian-Kubuntu/openSUSE) + modular `client/agent/` with `*.d/` extension hooks + async Flatpak GPO | Pending |
| **Hito 4** | *(In `../labwatch`)* Extension #1 server: Multi-Room engine + HTTPS Teacher Portal (`:8443`) with direct AD auth + tests | Pending |
| **Hito 5** | *(In `../labwatch`)* Extension #1 client agent plugged into `linux-ad-gpo` `*.d/` hooks + end-to-end VM validation | Pending |
| **Hito 6** | Optional extras: `dc02` Secondary DC HA, Kea DHCPv4, FreeRADIUS 802.1X, Pacman/Flatpak local cache | Pending |

---

## What Was Built & Verified in Hito 2

- **Modular Debian 13 Installer (`server/`):**
  - `server/install.sh` + `server/lib/{ui.sh,i18n.sh,i18n/{en,es}.sh}` (interactive & `--non-interactive`, regional auto-detection for `LOCALE`/`TIMEZONE`/`KEYMAP`).
  - `server/modules/01-samba-ad.sh` — Samba 4 AD DC (`allow dns updates = secure only`), Chrony MS-SNTP, Avahi mDNS (`*.local`), neutral shares (`wallpapers`, `profiles`, `shared`, `software`), neutral base OUs (`Workstations`, `Users`, `Groups`), reverse DNS zone.
  - `server/modules/02-gpo-api.sh` — Internal CA (`/etc/linux-ad-gpo/pki/ca.pem`) + SAN server cert, `/etc/linux-ad-gpo/server.conf` (`0640 root:linux-ad-gpo`), initial `agent-default` scoped token, hardened `linux-ad-gpo-api.service`, audit `logrotate`.
  - `server/modules/03-cockpit-plugins.sh` — Cockpit + `ad-directory` & `plasma-gpo` plugins.
  - `server/scripts/token-ctl.sh` (`linux-ad-gpo-token create|list|revoke`) and `server/scripts/load-demo-data.sh` (opt-in `[y/N]`, `--profile corporate|education|library`, `--clean`).
- **Neutral Bilingual Cockpit Plugins (`server/cockpit/`):**
  - `ad-directory`: users, workstations, batch actions, CSV/spreadsheet bulk import, groups, nested OUs, computers, password policy (`strict`/`relaxed`), EN/ES switcher, audit logging.
  - `plasma-gpo`: Machine/User GPO editor (KDE Kiosk/KCM, managed browsers, wallpapers upload, SMB/NFS shares, 3-state logon scripts, declarative Flatpak software), real AD DN links (OU/group/computer/user), fleet inventory (IP/MAC/distro/extensions), and Contract v1 registered extensions view.
- **Templates (`examples/ou-templates/`):** `corporate.json`, `education.json`, `library.json`.
- **Verification:** `bash -n`, `py_compile`, `node --check`, JSON validation, **21/21 unit & integration tests passing**, and neutrality check passing.

---

## Verification Commands

```bash
for f in $(find server tools -name '*.sh'); do bash -n "$f"; done
python3 -m py_compile $(find server tests -name '*.py')
for f in $(find server -name '*.js'); do node --check "$f"; done
python3 -m unittest discover -s tests -v
```
