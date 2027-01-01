# ADR-001: Enterprise Platform Separation & Extension Contract v1

- **Date:** 2026-12-07
- **Status:** Accepted
- **Repositories:** `linux-ad-gpo` (Core), `aulawatch` (Extension #1)

## Context

The v1.x deployment (`despliegue-inemmac`) proved multi-distro Samba 4 AD + KDE Plasma 6 GPO management in production, but coupled core AD/GPO functionality with classroom monitoring inside a single daemon (`vigia-server.py:8765`), hardcoded school OU names, embedded large Python blocks in Bash heredocs, and maintained two overlapping client GPO sync mechanisms (`kde-gpo-sync.py` via LDAP + `aula-gpo-ad-sync.sh` via HTTP).

## Decisions

1. **100 % neutral, extensible Core (`linux-ad-gpo`) + Extension #1 (`aulawatch`):**
   - `linux-ad-gpo` contains zero references to `aulawatch` or education terminology.
   - All integrations use the versioned public contract ([docs/CONTRACT-V1.md](../CONTRACT-V1.md)): `extensions.d/`, `tokens.d/`, `/api/v1/*`, and 5 client `*.d/` hooks (`xdg-layers.d/`, `firefox-policies.d/`, `guards/`, Polkit ordering, `inventory.d/`).
2. **Unified GPO Engine (retire `kde-gpo-sync.py` / `OU=PoliticasLinux`):**
   - Replace the dual GPO sync mechanism with a single `/api/v1/gpo` engine evaluating real AD DNs/OUs from `sam.ldb` + `SYSVOL`, paired with client offline cache (`/var/cache/linux-ad-gpo/`) and multi-DC failover (`DC_SERVERS`).
   - Eliminates `python-ldap3` / `python-gssapi` client dependencies across distros.
3. **Internal CA + HTTPS by default:**
   - Server installation generates an internal CA (`/etc/linux-ad-gpo/pki/ca.pem`) and serves `linux-ad-gpo-api` (`:8760`) over HTTPS by default. Extensions (e.g., `aulawatch` on `:8443`) can reuse the same CA.
4. **Enterprise security hygiene from day 1:**
   - Role-scoped API tokens (`agent`, `extension:read`, `admin`) in `/etc/linux-ad-gpo/tokens.d/` stored as SHA-256 hashes.
   - Structured JSONL audit log in `/var/log/linux-ad-gpo/audit.jsonl`.
   - `aulawatch` uses a single unified HTTPS port (`:8443`) for both its Teacher Portal and agent API.
5. **Modular Python packages & cross-machine Git continuity:**
   - Implement server and client logic as real Python packages tested with `pytest` in GitHub Actions.
   - Track live state inside Git via `AGENTS.md` and `docs/PROJECT-STATUS.md` so work resumes cleanly across desktop and laptop.

## Consequences

- `linux-ad-gpo` can be adopted by enterprises, universities, offices, libraries, and schools alike.
- New extensions can be built cleanly against Contract v1 without modifying `linux-ad-gpo`.
- Delivery proceeds in short, verifiable milestones (Hitos 0–6) so a working v2.0 reaches VM testing quickly while leaving clean seams for HA (`dc02`), Kea DHCPv4, and optional caches in Hito 6.
