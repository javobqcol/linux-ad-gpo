# Project Status — `linux-ad-gpo`

> **Purpose:** Single source of truth for resuming work seamlessly across machines (desktop ↔ laptop). Update this file at the end of every milestone or session.

- **Last updated:** 2026-12-16
- **Active milestone:** **v2.0.0 Release-Ready & Clean-Install Verified** — Review Queue **100 % cleared (`R-01..R-26`)**; **74/74 tests passing**; verified live from scratch on clean Debian 13 (`v3-dc01`, 7/7 services healthy on first try). Includes `sudo_groups` GPO (`visudo -cf`), closed GNOME/GDM scope ([DE-SUPPORT-MATRIX.md](DE-SUPPORT-MATRIX.md)), key-only `linux-ad-gpo-deploy`, simplified `client-deploy` (LAN discovery merged into main table + multi-select + Contract v1 `client_deploy` hook), CUPS IPP Everywhere GPO, kernel `mount --bind` Folder Redirection GPO, AD `thumbnailPhoto` profile photos (Cockpit + Core API + AccountsService KDE/GNOME), standardized `--help` on all CLIs + `man linux-ad-gpo(8)`, and refreshed v2.0.0 `README.md`/`README.es.md`.
- **Review queue (read before coding):** [REVIEW-QUEUE.md](REVIEW-QUEUE.md) *(0 open items, 0/5 Small UI Polish)*
- **Next agreed step:** Capture 3–4 clean screenshots, tag & publish GitHub Release `v2.0.0` (alongside `labwatch` `v2.1.0`), and send authentic community announcements (`samba@lists.samba.org` + Reddit).

---

## Roadmap & Progress

| Milestone | Scope | Status |
|---|---|---|
| **Hito 0** | Governance, Git continuity (`AGENTS.md`, `PROJECT-STATUS.md`, `ADR-001`), normative `CONTRACT-V1.md`, `LICENSE`, starter CI | **Done** (`2999103`) |
| **Hito 1** | `server/api/`: DN/OU-aware GPO engine, `/api/v1/*` REST server, scoped `tokens.d/`, JSONL `audit.jsonl`, `extensions.d/`, inventory, wallpapers + 16 unit/integration tests | **Done** (`8508ef0`) |
| **VM Lab** | `tools/vm-lab/`: `lab-dc01.sh` (Debian 13 cloud-init, single NIC `10.10.0.10` behind libvirt NAT+DHCP router `10.10.0.1`, Btrfs `+C` NoCOW, snapshots) & `lab-client.sh` + enterprise README (KVM/VirtualBox/VMware) | **Done** (`fb966ad`) |
| **Hito 2** | `server/`: Debian 13 installer (`install.sh` EN/ES + regional auto-detect), `01-samba-ad.sh`, `02-gpo-api.sh` (CA/HTTPS `:8760` + `tokens.d/` + logrotate), `03-cockpit-plugins.sh` (`ad-directory` & `plasma-gpo` EN/ES + Flatpak GPO + Extensions view), `token-ctl.sh`, `load-demo-data.sh` (`--clean`), `examples/ou-templates/` | **Done** (`84234b2`, verified live on `v2-dc01`) |
| **Hito 3** | `client/`: Multi-distro `deploy.sh` (Arch/Fedora/Debian-Kubuntu/openSUSE) + modular `client/agent/` with all 5 Contract v1 `*.d/` hooks + async Flatpak worker + unit tests | **Done** (verified live 4/4 distros + 26/26 tests) |
| **Hito 4** | *(In `../labwatch`)* Extension #1 server: Multi-Room engine + HTTPS Teacher Portal (`:8443`) with direct AD auth + tests | **Done** (live on `v2-dc01`) |
| **Hito 5** | *(In `../labwatch`)* Extension #1 client agent plugged into `linux-ad-gpo` `*.d/` hooks + end-to-end VM validation | **Done** (verified live 4/4 distros) |
| **Hito 6** | Review Queue `R-01..R-23` hardening, SDDM theme presets & scaling (`R-10`), pure AD DC `smb.conf` + `linux-ad-gpo-share` + Kerberized NFSv4 (`R-11`), zero-reboot live apply (`R-15`), Flathub catalog search + live Flatpak inventory (`R-23`), `tools/verify-gpo.py` (`R-17`), opt-in Cockpit addons (`gpo-wizard`, `client-deploy` via `linux-ad-gpo-addon`), and native GNOME `dconf` backend (`gnome_dconf.py`) | **Done** (**Core v2.0 ready**, 59/59 tests) |

---

## What Was Built & Verified in Hito 3

- **Modular Python Workstation Agent (`client/agent/`):**
  - `config.py`, `api_client.py` (HTTPS + Domain CA validation + `X-API-Token` + multi-DC failover + `/var/cache/linux-ad-gpo/` offline cache).
  - `kiosk.py` (reversible KDE Plasma 6 XDG overlays, `kscreenlockerrc`, hidden `.desktop` entries, `logon-scripts`, core `*.core` execution guards without touching extension guards, per-user `/run/linux-ad-gpo/state/<uid>.json` for Polkit USB, PAM `clean_downloads_on_login`).
  - `browsers.py` (Chrome/Chromium `10-linux-ad-gpo.json`, Firefox `10-core.json` + Contract v1 `merge_firefox_dropins()` merger).
  - `system_rules.py` (`faillock`, anti-sleep/PowerDevil, TTY, Bluetooth, Baloo, KWin, scheduled poweroff, cached SDDM/lockscreen/Plasma wallpapers).
  - `shares.py` (SMB Kerberos SSO + machine-keytab fallback + NFS mounts into `~/Shares/`).
  - `flatpak_worker.py` (pure planner `compute_flatpak_plan`, hash-based trigger `write_flatpak_desired_if_changed`, idle systemd worker).
  - `inventory_report.py` (MAC, distro, Flatpak status, and Contract v1 `inventory.d/*.json` extension snippets up to 16 KiB).
  - `sync.py` (unified CLI: full sync under `flock`, `--pam`, `--merge-firefox`, `--flatpak`, `--check-usb <user>`).
- **Multi-Distro Orchestrator & Modules (`client/`):**
  - `client/deploy.sh` + `client/client.conf.example` (interactive menu + non-interactive `--host`/`--tasks` CLI + `--fetch-creds` from DC).
  - `client/lib/pkg-compat.sh` (`pacman`/`dnf`/`apt`/`zypper`, lock recovery, SELinux `restorecon`, `nss-mdns`, `nsupdate` included in `ad_join`).
  - `client/lib/ssh-runner.sh` (tarball bundler for `client/agent/` + `agent.token` + `ca.pem` upload).
  - `client/lib/00-ad-join.sh` (`net ads join`, Kerberos, SSSD with explicit `ad_server` + native `dyndns_update = True` + `userWorkstations` filter, distro PAM/NSS).
  - `client/lib/01-base-sddm.sh` (neutral KDE Plasma 6 baseline, ZRAM, WoL, `earlyoom`, KWallet disable, neutral Qt6 QML SDDM theme probing `/api/v1/health`).
  - `client/lib/02-gpo-agent.sh` (installs Python package, OS CA trust store integration, all 5 Contract v1 `*.d/` hooks, PAM hook with openSUSE stateless support, `linux-ad-gpo-sync.timer` every 30s, idle `linux-ad-gpo-flatpak.service`).
- **Verification:** `bash -n` (including rendered remote payload), `py_compile`, `node --check`, JSON validation, neutrality check, **26/26 unit & integration tests passing**, and **live 4/4 VM validation** against `v2-dc01` (`ad.ucosa.com`):
  - `WKST-DEBIAN` (Debian 13 Trixie, `apt`), `WKST-ARCH` (Arch Linux, `pacman`), `WKST-FEDORA` (Fedora 45 KDE + SELinux Enforcing, `dnf`), `WKST-OPENSUSE` (openSUSE Tumbleweed, `zypper` + stateless PAM) — all joined to `OU=Workstations`, registered in AD DNS via SSSD `dyndns_update`, trusting the domain CA over HTTPS `:8760`, and reporting live GPO + inventory to Cockpit.
- **Post-lab polish included:** Full EN/ES i18n coverage across all Cockpit rules/modals/toasts (`ad-directory` & `plasma-gpo`), Brave/Microsoft Edge/LibreWolf managed browser policy dirs, Cockpit inventory cleanup & AD computer disable/enable actions, IP-target hostname fix in `00-ad-join.sh`, and Debian `update-ca-certificates` precedence fix in `02-gpo-agent.sh`.

---

## Verification Commands

```bash
for f in $(find server client tools -name '*.sh'); do bash -n "$f"; done
python3 -m py_compile $(find server client tests -name '*.py')
for f in $(find server -name '*.js'); do node --check "$f"; done
python3 -m unittest discover -s tests -v
```
