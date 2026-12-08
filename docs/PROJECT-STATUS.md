# Project Status — `linux-ad-gpo`

> **Purpose:** Single source of truth for resuming work seamlessly across machines (desktop ↔ laptop). Update this file at the end of every milestone or session.

- **Last updated:** 2026-12-07
- **Active milestone:** Hito 1 — Core GPO Engine & REST API (`server/api/`) (**completed & verified**)
- **Next agreed milestone:** Hito 2 — Debian 13 Server Installer, Samba 4 AD DC, internal CA/TLS, Cockpit `ad-directory` & `plasma-gpo` (i18n EN/ES), `token-ctl.sh`, and `load-demo-data.sh` (plus VM test lab setup)

---

## Roadmap & Progress

| Milestone | Scope | Status |
|---|---|---|
| **Hito 0** | Governance, Git continuity (`AGENTS.md`, `PROJECT-STATUS.md`, `ADR-001`), normative `CONTRACT-V1.md`, `LICENSE`, starter CI | **Done** (`a3eec6c`) |
| **Hito 1** | `server/api/`: DN/OU-aware GPO engine, `/api/v1/*` REST server, scoped `tokens.d/`, JSONL `audit.jsonl`, `extensions.d/`, inventory, wallpapers + 16 unit/integration tests | **Done** (verified) |
| **Hito 2** | `server/`: Debian 13 installer, Samba 4 AD DC, internal CA/TLS, `token-ctl.sh`, Cockpit `ad-directory` & `plasma-gpo` (i18n EN/ES), `load-demo-data.sh` | Pending |
| **Hito 3** | `client/`: Multi-distro `deploy.sh` (Arch/Fedora/Debian-Kubuntu/openSUSE) + modular `client/agent/` with `*.d/` extension hooks + async Flatpak GPO | Pending |
| **Hito 4** | *(In `../labwatch`)* Extension #1 server: Multi-Room engine + HTTPS Teacher Portal (`:8443`) with direct AD auth + tests | Pending |
| **Hito 5** | *(In `../labwatch`)* Extension #1 client agent plugged into `linux-ad-gpo` `*.d/` hooks + end-to-end VM validation | Pending |
| **Hito 6** | Optional extras: `dc02` Secondary DC HA, Kea DHCPv4, FreeRADIUS 802.1X, Pacman/Flatpak local cache | Pending |

---

## What Was Built & Verified in Hito 1

- **Core Python package (`server/api/`, stdlib-only + optional Pillow):**
  - `config.py` — typed `ServerConfig` loader for `/etc/linux-ad-gpo/server.conf`.
  - `atomic.py` — atomic JSON/bytes writes, host/MAC normalization, ARP lookup.
  - `tokens.py` — `TokenStore` for `/etc/linux-ad-gpo/tokens.d/*.json` with SHA-256 hashing, constant-time verification, and role hierarchy (`agent`, `extension:read`, `admin`).
  - `audit.py` — thread-safe structured JSONL audit logger (`/var/log/linux-ad-gpo/audit.jsonl`).
  - `ad_directory.py` — `ADDirectory` querying `sam.ldb` via `ldbsearch` (folded LDIF + base64 UTF-8, TTL cache, Root→Leaf ancestor OU chain extraction, cycle-safe recursive `memberOf`).
  - `gpo_engine.py` — 100 % AD-neutral GPO precedence engine (`Machine -> User`; `Root OU -> ... -> Leaf OU -> Group -> Object`), dependent-rule guards, `shared_resources`, `logon_scripts` (3-state + master switch), `flatpak_apps` (`install`/`absent`/`unset` + App ID regex validation), and deterministic `rules_hash`.
  - `inventory.py` — atomic `<HOST>.json` inventory store with MAC persistence and `extensions` dict sanitization.
  - `wallpapers.py` — safe wallpaper serving with path traversal protection and optional JPEG thumbnails.
  - `extensions.py` — `/etc/linux-ad-gpo/extensions.d/*.json` registry reader.
  - `server.py` — `ThreadingHTTPServer` (+ optional TLS 1.2+) implementing all Contract v1 `/api/v1/*` endpoints with RBAC (`401`/`403`) and audit logging.
- **Automated tests (`tests/`):** 16 unit & HTTP integration tests passing (`unittest` + `pytest` compatible).

---

## Locked Architectural Decisions (see `docs/adr/ADR-001-platform-and-extension-contract.md`)

1. **Unified GPO engine:** Retire legacy `kde-gpo-sync.py` / `OU=PoliticasLinux` / `python-ldap3` on clients. Use `/api/v1/gpo` backed by real `sam.ldb` DN/OU inheritance + `SYSVOL` + client offline cache (`/var/cache/linux-ad-gpo/`) + multi-DC failover (`DC_SERVERS`).
2. **HTTPS by default:** Generate an internal CA (`/etc/linux-ad-gpo/pki/ca.pem`) during server install and serve `linux-ad-gpo-api` (`:8760`) over HTTPS by default (optional HTTP override only for local dev).
3. **Scoped tokens & audit log:** File-based role-scoped tokens in `/etc/linux-ad-gpo/tokens.d/` (`agent`, `extension:read`, `admin`) + structured JSONL audit log in `/var/log/linux-ad-gpo/audit.jsonl`.
4. **Zero-coupling Extension Contract v1:** Server registry (`extensions.d/`), `/api/v1/*`, and 5 client `*.d/` hooks (`xdg-layers.d/`, `firefox-policies.d/`, `guards/`, Polkit ordering, `inventory.d/`).
5. **Modular Python packages:** Real packages in `server/api/` and `client/agent/` packaged cleanly for SSH deploy and unit-tested with `unittest`/`pytest` in GitHub Actions.

---

## Verification Commands

```bash
python3 -m py_compile server/api/*.py tests/*.py
python3 -m unittest discover -s tests -v
# Or with pytest (used in CI):
pytest -v
```
