# Project Status — `linux-ad-gpo`

> **Purpose:** Single source of truth for resuming work seamlessly across machines (desktop ↔ laptop). Update this file at the end of every milestone or session.

- **Last updated:** 2026-12-07
- **Active milestone:** Hito 0 — Governance, continuity & Extension Contract v1 (**completed, pending review**)
- **Next agreed milestone:** Hito 1 — Core GPO Engine (`gpo_engine.py`, `ad_directory.py`, `linux-ad-gpo-api`, `tokens.d`, `audit.jsonl`, `pytest`)

---

## Roadmap & Progress

| Milestone | Scope | Status |
|---|---|---|
| **Hito 0** | Governance, Git continuity (`AGENTS.md`, `PROJECT-STATUS.md`, `ADR-001`), normative `CONTRACT-V1.md`, `LICENSE`, starter CI | **Done** |
| **Hito 1** | `server/api/`: DN/OU-aware GPO engine, `/api/v1/*` REST server, scoped `tokens.d/`, JSONL `audit.jsonl`, `pytest` suite | Pending |
| **Hito 2** | `server/`: Debian 13 installer, Samba 4 AD DC, internal CA/TLS, Cockpit `ad-directory` & `plasma-gpo` (i18n EN/ES), `load-demo-data.sh` | Pending |
| **Hito 3** | `client/`: Multi-distro `deploy.sh` (Arch/Fedora/Debian-Kubuntu/openSUSE) + modular `client/agent/` with `*.d/` extension hooks + async Flatpak GPO | Pending |
| **Hito 4** | *(In `../labwatch`)* Extension #1 server: Multi-Room engine + HTTPS Teacher Portal (`:8443`) with direct AD auth + `pytest` | Pending |
| **Hito 5** | *(In `../labwatch`)* Extension #1 client agent plugged into `linux-ad-gpo` `*.d/` hooks + end-to-end VM validation | Pending |
| **Hito 6** | Optional extras: `dc02` Secondary DC HA, Kea DHCPv4, FreeRADIUS 802.1X, Pacman/Flatpak local cache | Pending |

---

## Locked Architectural Decisions (see `docs/adr/ADR-001-platform-and-extension-contract.md`)

1. **Unified GPO engine:** Retire legacy `kde-gpo-sync.py` / `OU=PoliticasLinux` / `python-ldap3` on clients. Use `/api/v1/gpo` backed by real `sam.ldb` DN/OU inheritance + `SYSVOL` + client offline cache (`/var/cache/linux-ad-gpo/`) + multi-DC failover (`DC_SERVERS`).
2. **HTTPS by default:** Generate an internal CA (`/etc/linux-ad-gpo/pki/ca.pem`) during server install and serve `linux-ad-gpo-api` (`:8760`) over HTTPS by default (optional HTTP override only for local dev).
3. **Scoped tokens & audit log:** File-based role-scoped tokens in `/etc/linux-ad-gpo/tokens.d/` (`agent`, `extension:read`, `admin`) + structured JSONL audit log in `/var/log/linux-ad-gpo/audit.jsonl`.
4. **Zero-coupling Extension Contract v1:** Server registry (`extensions.d/`), `/api/v1/*`, and 5 client `*.d/` hooks (`xdg-layers.d/`, `firefox-policies.d/`, `guards/`, Polkit ordering, `inventory.d/`).
5. **Modular Python packages:** Real packages in `server/api/` and `client/agent/` packaged cleanly for SSH deploy and unit-tested with `pytest` in GitHub Actions.

---

## Verification Commands

```bash
# Once Hito 1+ code exists:
pytest -v
```
