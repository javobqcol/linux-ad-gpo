# linux-ad-gpo

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Server: Debian 13](https://img.shields.io/badge/Server-Debian%2013%20Trixie-A81D33.svg)](#architecture)
[![Clients: Multi-Distro Plasma 6](https://img.shields.io/badge/Clients-Arch%20%7C%20Fedora%20%7C%20Debian%20%7C%20openSUSE-1793D1.svg)](#multi-distro-client-support)
[![Contract: Extension v1](https://img.shields.io/badge/Extension%20Contract-v1.0-2ea44f.svg)](docs/CONTRACT-V1.md)

> **Enterprise-grade, open-source Samba 4 Active Directory + KDE Plasma 6 GPO management platform for multi-distro Linux desktop fleets — 100 % neutral, self-hosted, and extensible by contract.**
>
> *Versión en español: [README.es.md](README.es.md)*

---

## Table of Contents

1. [Why `linux-ad-gpo` Exists](#why-linux-ad-gpo-exists)
2. [Architecture](#architecture)
3. [Core Design & Enterprise Capabilities](#core-design--enterprise-capabilities)
4. [Networking & DNS Design (No Legacy `isc-dhcp-server`)](#networking--dns-design-no-legacy-isc-dhcp-server)
5. [Open Extension Platform (`Contract v1`)](#open-extension-platform-contract-v1)
6. [Multi-Distro Client Support](#multi-distro-client-support)
7. [Fast VM Test Lab (KVM / QEMU)](#fast-vm-test-lab-kvm--qemu)
8. [Roadmap & Project Status](#roadmap--project-status)
9. [License](#license)

---

## Why `linux-ad-gpo` Exists

Linux has mature directory servers (Samba 4 AD, FreeIPA), yet organizations migrating desktop fleets to Linux still lack a clean, lightweight, open-source equivalent to **Active Directory + Group Policy Management (GPMC)** for KDE Plasma 6 workstations across multiple distributions.

**`linux-ad-gpo`** fills that gap with zero vendor lock-in and zero downstream coupling:

- Works for **enterprises, offices, universities, libraries, public agencies, and schools** without hardcoded organizational units or domain-specific assumptions.
- Uses **real Active Directory Distinguished Names (`sam.ldb`)** and **SYSVOL** for deterministic GPO inheritance across nested OUs, groups, and individual machines/users.
- Built as an **open platform** with a versioned [Extension Contract v1](docs/CONTRACT-V1.md), enabling specialized products (such as [`labwatch`](../labwatch) for classroom control, remote support, CMDB, or SIEM integrations) to plug in cleanly without touching core code.

---

## Architecture

```mermaid
flowchart TB
    subgraph CORE["linux-ad-gpo Core Platform (Debian 13 — 100% Neutral)"]
        direction TB
        AD["Samba 4 AD DC (dc01 + optional dc02 HA)<br/>LDAP · Kerberos · DNS :53 · SYSVOL · Chrony NTP"]
        API["linux-ad-gpo-api (HTTPS :8760)<br/>DN/OU GPO Engine · Inventory · Wallpapers · Directory · Extensions"]
        SEC["Enterprise Security Layer<br/>Internal CA (pki/ca.pem) · Scoped Tokens (tokens.d/) · Audit JSONL"]
        UI["Cockpit Web UI (:9090, i18n EN/ES)<br/>ad-directory · plasma-gpo"]
        AD <--> API
        SEC --> API
        AD <--> UI
        API <--> UI
    end

    subgraph EXTS["Extension Ecosystem (Extension Contract v1)"]
        direction TB
        EXT1["Extension #1: labwatch<br/>Multi-Room Classroom Suite + HTTPS Teacher Portal (:8443)"]
        EXTN["Future Extensions (#2, #3...)<br/>Remote Support · Asset/CMDB · Print Quota · Signage · SIEM"]
    end

    subgraph CLIENTS["Multi-Distro Linux Workstations (KDE Plasma 6)"]
        direction TB
        SSSD["SSSD (ad_server explicit + dyndns_update=True + Avahi *.local)"]
        AGENT["linux-ad-gpo-agent (PAM + timer + async Flatpak worker)<br/>Exposes generic *.d/ hooks: xdg-layers.d · firefox-policies.d · guards · polkit · inventory.d"]
        EXTAG["Optional Extension Agents<br/>Compose via *.d/ hooks with zero file collisions"]
    end

    EXT1 -- "HTTPS + extension:read token" --> API
    EXTN -. "Contract v1" .-> API
    SSSD <--> AD
    AGENT -- "HTTPS + agent token" --> API
    EXTAG -. "Client *.d/ hooks" .-> AGENT
```

---

## Core Design & Enterprise Capabilities

### 1. Real AD DN/OU GPO Evaluation Engine (`server/api/gpo_engine.py`)
- Queries real computer and user DNs from `sam.ldb` (with TTL caching and cycle-safe recursive `memberOf` group resolution).
- Strict, deterministic inheritance order (later rules override earlier ones):
  1. **Machine scope (`scope: "machine"`):** `Root OU → … → Leaf OU → Computer Group → Computer`
  2. **User scope (`scope: "user"`):** `Root OU → … → Leaf OU → User Group → User`
- **Declarative policy domains:**
  - **KDE Plasma 6 Kiosk & UX:** Non-destructive, reversible per-user XDG overlays (`kdeglobals`, `kscreenlockerrc`, hidden `.desktop` entries, automatic `ksycoca6` refresh, wallpapers for SDDM / desktop / lockscreen).
  - **Browsers:** Chrome, Chromium, and Firefox / Firefox ESR enterprise policies (URL blocklist/allowlist, incognito, DevTools, extensions, DoH, SafeSearch, homepage, managed bookmarks).
  - **System & Power:** `faillock` thresholds, anti-sleep/PowerDevil policies, Bluetooth lock, USB storage control via Polkit, scheduled daily poweroff.
  - **Network Shares:** Auto-discovered SMB (Kerberos SSO) and NFS mounts (`ro`/`rw`) with merge/override semantics.
  - **Logon Scripts:** Generic 3-state (`enabled` / `disabled` / `unset`) + master switch, executed under `nice -n 19 ionice -c 3`.
  - **Declarative Flatpak Deployment (`scope: "machine"`):** Linux equivalent of MSI software deployment (`install` / `absent` / `unset` + optional local HTTP mirror), applied asynchronously by an idle-priority systemd worker only when `rules_hash` changes.
- **Resilience:** Client offline GPO cache (`/var/cache/linux-ad-gpo/`) and multi-DC failover (`DC_SERVERS`).

### 2. Enterprise Security by Default
- **Internal CA & HTTPS (`:8760`):** Automatic domain CA (`/etc/linux-ad-gpo/pki/ca.pem`) serving TLS 1.2+ by default and reusable by extensions.
- **Role-Scoped Tokens (`/etc/linux-ad-gpo/tokens.d/`):** Stored exclusively as SHA-256 hashes and verified in constant time (`hmac.compare_digest`), separating `agent`, `extension:read`, and `admin` privileges.
- **Structured Audit Log (`/var/log/linux-ad-gpo/audit.jsonl`):** JSONL trail of authentication failures, inventory updates, and administrative actions.
- **i18n & Regional Auto-Detection:** English (`en`) default + complete Spanish (`es`) UI/CLI/docs; inherits `LOCALE`, `TIMEZONE`, and `KEYMAP` from the server environment.

---

## Networking & DNS Design (No Legacy `isc-dhcp-server`)

`linux-ad-gpo` retires the EOL `isc-dhcp-server` and works natively with **any existing enterprise router** (MikroTik, pfSense, Cisco, Ubiquiti, libvirt, etc.):

1. **Domain Workstations (Linux/Windows):** Clients keep their own `A` and `PTR` DNS records updated directly in Samba AD via **SSSD `dyndns_update = True`** (Kerberos GSS-TSIG using the machine keytab `HOST$@REALM`), independent of the DHCP server.
2. **LAN Printers & Non-Domain Devices:** **Avahi / mDNS (`*.local`)** stays enabled across server and clients (and `.local` is forbidden as an AD domain name) so dynamic-IP printers and appliances resolve cleanly by hostname on the LAN.
3. **Host MAC Inventory:** Workstation agents report their Ethernet MACs directly to `/api/v1/inventory` (no `dhcpd.leases` scraping needed for Wake-on-LAN or CMDB extensions).
4. **Optional Kea DHCPv4 + DDNS:** Available as an opt-in server module for isolated networks or multi-VLAN setups where the DC itself must serve DHCP.

---

## Open Extension Platform (`Contract v1`)

`linux-ad-gpo` never hardcodes knowledge of downstream tools. Any extension integrates exclusively through [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md):

| Layer | Extension Interface | Purpose |
|---|---|---|
| **Server Discovery** | `/etc/linux-ad-gpo/server.conf` + `/etc/linux-ad-gpo/pki/ca.pem` | Read-only domain, DC, API, and CA discovery |
| **Server Registry** | `/etc/linux-ad-gpo/extensions.d/<ext>.json` + `GET /api/v1/extensions` | Register extension metadata, health, and UI links |
| **Server API** | `GET /api/v1/{directory/{ous,computers,groups},inventory,extensions}` | Scoped `extension:read` access to AD topology and host MACs |
| **Client XDG Layers** | `/etc/linux-ad-gpo/xdg-layers.d/*.conf` | Priority-ordered KDE Plasma 6 overlays (e.g. `20-ext` above `50-core`) |
| **Client Browsers** | Chrome `managed/*.json` + `/run/linux-ad-gpo/firefox-policies.d/*.json` | Atomic drop-in browser policy composition without clobbering core |
| **Client Exec Guards** | `/run/linux-ad-gpo/guards/$USER/<app>.<owner>` | Non-destructive reversible app guards (`*.core`, `*.<ext>`) |
| **Client Polkit** | `/etc/polkit-1/rules.d/20-<ext>-*.rules` ahead of `49-linux-ad-gpo-*` | Clean fallthrough authorization for USB/devices |
| **Client Inventory** | `/run/linux-ad-gpo/inventory.d/<ext>.json` | Extensions report status/version into central host inventory |

- **Official Extension #1:** [`labwatch`](../labwatch) — multi-room classroom monitoring, exam/attention modes, and standalone HTTPS Teacher Portal (`:8443`).

---

## Multi-Distro Client Support

Single modular orchestrator (`client/deploy.sh`) + unit-tested Python agent (`client/agent/`) supporting KDE Plasma 6 on:

- **Arch Linux / EndeavourOS** (`pacman`)
- **Fedora KDE** (`dnf` + SELinux `restorecon` + `authselect`)
- **Debian 13 KDE / Kubuntu** (`apt` + `pam-auth-update`)
- **openSUSE Leap 16.1 / Tumbleweed KDE** (`zypper` + `pam-config` + stateless `/usr/lib/pam.d/sddm`)

---

## Fast VM Test Lab (KVM / QEMU)

Provision a clean, snapshot-ready Debian 13 lab DC (`10.10.0.10`) behind a libvirt NAT+DHCP router (`10.10.0.1`) in ~2 minutes (Btrfs `+C` NoCOW friendly):

```bash
# 1. Create isolated NAT+DHCP router network (gpo-v2-net) and Debian 13 DC (10.10.0.10)
sudo ./tools/vm-lab/lab-dc01.sh up

# 2. Save a compact clean snapshot (revert anytime in 3s with 'reset')
sudo ./tools/vm-lab/lab-dc01.sh snapshot

# 3. Create any KDE Plasma 6 client attached to gpo-v2-net
sudo ./tools/vm-lab/lab-client.sh create v2-wkst01 /path/to/distro-kde.iso
```

---

## Roadmap & Project Status

Track live milestone progress, architectural decisions, and cross-machine handoff notes in:

- [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) — Current milestone status & verification commands
- [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — Normative Extension Contract v1 specification
- [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md) — Architecture Decision Record

```bash
# Run core unit & HTTP integration tests (zero external dependencies)
python3 -m unittest discover -s tests -v
```

---

## License

GNU General Public License v3.0 or later ([LICENSE](LICENSE)).
