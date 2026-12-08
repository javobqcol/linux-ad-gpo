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
3. [Core Capabilities & Technical Design](#core-capabilities--technical-design)
4. [Networking, DNS & Service Discovery](#networking-dns--service-discovery)
5. [Open Extension Platform (`Contract v1`)](#open-extension-platform-contract-v1)
6. [Technical Reference (Ports, Paths & Systemd)](#technical-reference-ports-paths--systemd)
7. [Multi-Distro Client Support](#multi-distro-client-support)
8. [Quick Start: Creating Your First GPO in Cockpit](#quick-start-creating-your-first-gpo-in-cockpit)
9. [Testing in Virtual Machines (KVM · VirtualBox · VMware)](#testing-in-virtual-machines-kvm--virtualbox--vmware)
10. [Roadmap, Tests & Status](#roadmap-tests--status)
11. [License](#license)

---

## Why `linux-ad-gpo` Exists

Linux has mature directory servers (Samba 4 AD, FreeIPA), yet organizations running Linux desktop fleets still lack a clean, lightweight, open-source equivalent to **Active Directory + Group Policy Management (GPMC)** for KDE Plasma 6 workstations across multiple distributions.

**`linux-ad-gpo`** provides that layer with zero vendor lock-in and zero domain-specific assumptions:

- **100 % domain-agnostic:** Fits enterprises, offices, universities, libraries, public agencies, and schools with no hardcoded OUs or roles.
- **Real AD inheritance:** Evaluates actual Active Directory Distinguished Names (`sam.ldb`) and replicated **SYSVOL** policies across nested OUs, groups, and individual machines/users.
- **Extensible open platform:** Exposes a versioned [Extension Contract v1](docs/CONTRACT-V1.md) so specialized tools (such as [`labwatch`](../labwatch) for classroom control, remote support, CMDB, print quotas, or SIEM) integrate cleanly without modifying core code.

---

## Architecture

```mermaid
flowchart TB
    subgraph CORE["linux-ad-gpo Core Platform (Debian 13 — 100% Neutral)"]
        direction TB
        AD["Samba 4 AD DC (dc01 + optional dc02 HA)<br/>LDAP · Kerberos · Internal DNS :53 · SYSVOL · Chrony NTP"]
        API["linux-ad-gpo-api (HTTPS :8760)<br/>DN/OU GPO Engine · Inventory · Wallpapers · Directory · Extensions"]
        SEC["Security & Audit Layer<br/>Internal CA (pki/ca.pem) · Scoped Tokens (tokens.d/) · Audit JSONL"]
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
        SSSD["SSSD (explicit ad_server + dyndns_update=True + Avahi *.local)"]
        AGENT["linux-ad-gpo-agent (PAM + timer + async Flatpak worker)<br/>Generic *.d/ hooks: xdg-layers.d · firefox-policies.d · guards · polkit · inventory.d"]
        EXTAG["Optional Extension Agents<br/>Compose via *.d/ hooks with zero file collisions"]
    end

    EXT1 -- "HTTPS + extension:read token" --> API
    EXTN -. "Contract v1" .-> API
    SSSD <--> AD
    AGENT -- "HTTPS + agent token" --> API
    EXTAG -. "Client *.d/ hooks" .-> AGENT
```

---

## Core Capabilities & Technical Design

### 1. AD-Native GPO Evaluation Engine (`server/api/gpo_engine.py`)
- Reads real computer (`sAMAccountName=<HOST>$`) and user (`sAMAccountName=<USER>`) DNs from `sam.ldb` (with 30 s TTL cache and cycle-safe recursive `memberOf` group expansion).
- Deterministic precedence order (later rules override earlier ones):
  1. **Machine scope (`scope: "machine"`):** `Root OU → … → Leaf OU → Computer Group → Computer`
  2. **User scope (`scope: "user"`):** `Root OU → … → Leaf OU → User Group → User`
- **Declarative policy domains:**
  - **KDE Plasma 6 Kiosk & UX:** Non-destructive, reversible per-user XDG overlays (`kdeglobals` with per-key `[$i]`, `kscreenlockerrc`, hidden `.desktop` overlays, automatic `ksycoca6` rebuild, wallpapers for SDDM / desktop / lockscreen).
  - **Managed Browsers:** Enterprise policies for Google Chrome, Chromium, **Brave**, **Microsoft Edge**, and Mozilla Firefox / Firefox ESR / LibreWolf (URL blocklist/allowlist, incognito, DevTools, extensions, DoH, SafeSearch, homepage, managed bookmarks).
  - **System, Quarantine & Power:** `faillock` thresholds, anti-sleep (`systemd` + PowerDevil), Bluetooth disable, Polkit USB storage control based on resolved per-user GPO state, daily scheduled poweroff, and **real AD host quarantine** (disabling a computer in Cockpit kicks active AD sessions and wipes SSSD offline credential cache).
  - **Network Shares:** Auto-discovered SMB (Kerberos SSO with machine-keytab fallback) and NFS mounts (`ro`/`rw`) with inheritance and explicit disable/override.
  - **Logon Scripts:** Generic 3-state (`enabled` / `disabled` / `unset`) + master switch, executed asynchronously under `nice -n 19 ionice -c 3`.
  - **Declarative Flatpak Software Deployment (`scope: "machine"`):** Cross-distro equivalent to MSI software deployment (`install` / `absent` / `unset` + optional local HTTP mirror), processed by an idle-priority systemd worker only when `rules_hash` changes.
- **Resilience & HA:** Deterministic `rules_hash` (`sha256:...`), client offline policy cache (`/var/cache/linux-ad-gpo/`), and multi-DC failover (`DC_SERVERS` for `dc01`/`dc02`).

### 2. Enterprise Security Model
- **Internal PKI & HTTPS (`:8760`):** Automatic domain CA (`/etc/linux-ad-gpo/pki/ca.pem`) serving TLS 1.2+ by default and reusable by extensions.
- **Role-Scoped Tokens (`/etc/linux-ad-gpo/tokens.d/`):** Stored solely as SHA-256 hashes and verified in constant time (`hmac.compare_digest`), isolating `agent`, `extension:read`, and `admin` privileges (`401`/`403` enforcement).
- **Structured Audit Log (`/var/log/linux-ad-gpo/audit.jsonl`):** Thread-safe JSONL trail of authentication failures, inventory reports, and administrative changes.
- **i18n & Regional Auto-Detection:** English (`en`) default + complete Spanish (`es`) UI/CLI/docs; inherits `LOCALE`, `TIMEZONE`, and `KEYMAP` from the server environment.

---

## Networking, DNS & Service Discovery

`linux-ad-gpo` integrates cleanly into any existing network infrastructure (MikroTik, pfSense, Cisco, Ubiquiti, libvirt, or dedicated LAN):

1. **Authoritative AD Internal DNS (Samba 4):** The DC serves DNS (`:53`) for the AD realm (e.g. `ad.example.internal`) with external forwarding (e.g. `1.1.1.1` / `8.8.8.8`) and automatic reverse DNS zone creation.
2. **Automatic Workstation DNS Registration (Kerberos GSS-TSIG):** Clients run SSSD with `dyndns_update = True`, `dyndns_update_ptr = True`, and explicit `ad_server` / `krb5_server` (avoiding `c-ares 1.34+` RFC 3597 SRV issues). Every workstation updates its own `A` and `PTR` records directly in Samba AD using its machine keytab (`HOST$@REALM`), regardless of which router provides DHCP.
3. **LAN Printers & Non-Domain Devices (Avahi / mDNS):** `avahi-daemon` and `nss-mdns` (`*.local`) remain enabled across the fleet — and `.local` is forbidden as an AD domain name — so network printers and non-domain appliances with dynamic IPs resolve cleanly by hostname on the LAN.
4. **Central MAC Inventory:** Workstation agents report their Ethernet MAC address directly via `POST /api/v1/inventory` (persisted across updates for Wake-on-LAN and CMDB extensions).
5. **Optional Kea DHCPv4 + DDNS:** Available as an opt-in server module for isolated networks or multi-VLAN topologies where the DC itself must act as the DHCP server.

---

## Open Extension Platform (`Contract v1`)

`linux-ad-gpo` never references downstream products. Any extension plugs in through [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md):

| Layer | Extension Interface | Behavior |
|---|---|---|
| **Server Discovery** | `/etc/linux-ad-gpo/server.conf` + `/etc/linux-ad-gpo/pki/ca.pem` | Read-only domain, DC, API, and CA discovery |
| **Server Registry** | `/etc/linux-ad-gpo/extensions.d/<ext>.json` + `GET /api/v1/extensions` | Register extension metadata, health check, and UI URL |
| **Core REST API** | `GET /api/v1/{directory/{ous,computers,groups},inventory,extensions}` | Scoped `extension:read` access to AD OUs, computers, groups, and host MACs |
| **Client XDG Layers** | `/etc/linux-ad-gpo/xdg-layers.d/*.conf` | Priority-ordered KDE Plasma 6 overlays (`20-ext` above `50-core`, never mutating `$HOME/.config/kdeglobals`) |
| **Client Browsers** | Chrome `managed/*.json` + `/run/linux-ad-gpo/firefox-policies.d/*.json` | Atomic drop-in browser policy merge without clobbering core |
| **Client Exec Guards** | `/run/linux-ad-gpo/guards/$USER/<app>.<owner>` | Non-destructive reversible app wrappers (`*.core`, `*.<ext>`) |
| **Client Polkit** | `/etc/polkit-1/rules.d/20-<ext>-*.rules` ahead of `49-linux-ad-gpo-*` | Clean fallthrough authorization for USB and devices |
| **Client Inventory** | `/run/linux-ad-gpo/inventory.d/<ext>.json` | Extension telemetry merged under `extensions{}` in central inventory |

- **Official Extension #1:** [`labwatch`](../labwatch) — multi-room classroom monitoring, exam/attention modes, and standalone HTTPS Teacher Portal (`:8443`).

---

## Technical Reference (Ports, Paths & Systemd)

| Component | Ports / Paths / Units |
|---|---|
| **Samba 4 AD DC** | DNS `53/tcp+udp`, Kerberos `88`, NTP `123/udp`, LDAP `389`, SMB `445`, LDAPS `636`, RPC `135` · `samba-ad-dc.service`, `chrony.service` |
| **Core REST API** | HTTPS `8760/tcp` · `/opt/linux-ad-gpo/api/`, `/etc/linux-ad-gpo/server.conf`, `/etc/linux-ad-gpo/tokens.d/` · `linux-ad-gpo-api.service` |
| **Cockpit Admin UI** | HTTPS `9090/tcp` · `/usr/share/cockpit/{ad-directory,plasma-gpo}/` · `cockpit.socket` |
| **Policy & Data Store** | `/var/lib/samba/sysvol/<DOMAIN>/linux-gpo/`, `/var/lib/linux-ad-gpo/inventory/`, `/srv/samba/wallpapers/`, `/var/log/linux-ad-gpo/audit.jsonl` |
| **Client Agent** | `/etc/linux-ad-gpo/`, `/usr/local/lib/linux-ad-gpo/`, `/run/linux-ad-gpo/`, `/var/cache/linux-ad-gpo/` · `linux-ad-gpo-sync.{service,timer}`, `linux-ad-gpo-flatpak.service`, `linux-ad-gpo-wol.service` |

---

## Multi-Distro Client Support

Single modular orchestrator (`client/deploy.sh`) + unit-tested Python agent (`client/agent/`) + enterprise Qt6 SDDM theme (3 presets: `dark`, `light`, `split` with live AD/network/battery SVG icons) verified live across all 4 KDE Plasma 6 families:

- **Arch Linux / EndeavourOS** (`pacman`)
- **Fedora KDE** (`dnf` + SELinux `restorecon` + `authselect`)
- **Debian 13 KDE / Kubuntu** (`apt` + `pam-auth-update` + `update-ca-certificates`)
- **openSUSE Leap 16.1 / Tumbleweed KDE** (`zypper` + `pam-config` + stateless `/usr/lib/pam.d/sddm`)

```bash
cp client/client.conf.example client/client.conf
# Edit DOMAIN, REALM, SERVER_IP, and SSH_USER

./client/deploy.sh --fetch-creds
./client/deploy.sh --host WKST-01,WKST-02 --tasks ad-join,base,agent --ssh-user sysadmin
```

> **Existing Samba 4 AD DC?** `server/install.sh` automatically detects `/var/lib/samba/private/sam.ldb`, skips provisioning, preserves all existing OUs/users/groups/computers, and starts with an empty policy store until you link GPOs in Cockpit.

---

## Quick Start: Creating Your First GPO in Cockpit

A clean installation starts with an empty policy store (unless you opt in to demo data via `./server/scripts/load-demo-data.sh`). Creating and enforcing your first policy takes under 2 minutes:

1. **Sign in to Cockpit** at `https://<SERVER-IP>:9090` and click **Limited access → Turn on administrative access** in the top bar (both `AD Directory` and `Linux GPO Policies` follow Cockpit's language automatically and refresh as soon as admin access is enabled).
2. **Organize your directory in `AD Directory`:**
   - Under **OUs**, create your organizational structure (e.g. `OU=Floor1` inside `OU=Workstations`, or `OU=Operations` inside `OU=Users`).
   - Under **Groups** / **Users** (or **Bulk Import** via CSV/Excel), create accounts and assign groups or allowed workstations.
   - Under **Computers**, move domain-joined workstations into their target OU.
3. **Create a policy in `Linux GPO Policies`:**
   - Click **`+ New GPO`** (or **`Load Starter GPOs`** to import neutral baseline policies).
   - Enter a name (e.g. `Workstation Power & Flatpak`) and pick the **Policy Scope**:
     - **Machine Configuration:** power/sleep rules, `faillock`, SDDM wallpaper, daily poweroff, and declarative **Flatpak apps** (`install` / `absent` / `unset`).
     - **User Configuration:** KDE Plasma 6 Kiosk & KCM restrictions, Chrome/Chromium/Firefox policies, desktop wallpaper, SMB/NFS shares, USB Polkit lock, and 3-state logon scripts.
   - Set only the rules you want to enforce (`Enabled` / `Disabled`); leave everything else `Unset` so lower-precedence GPOs remain untouched.
   - Click **`Save GPO`**.
4. **Link the GPO in `Active GPO Links`:**
   - Choose **Target Type** (`OU`, `AD Group`, `Specific Computer`, or `Specific User`), pick the AD target, select your GPO, and click **`Link`**.
   - **Precedence tip:** Machine GPOs apply first (`Root OU → Leaf OU → Group → Computer`), followed by User GPOs (`Root OU → Leaf OU → Group → User`). For example, link a locked desktop GPO to `OU=Users` and an unrestricted override GPO to `IT-Admins`!

> *Screenshots (`docs/images/cockpit-ad-directory.png`, `docs/images/cockpit-plasma-gpo.png`) can be added directly under `docs/images/` once captured from your deployment.*

---

## Testing in Virtual Machines (KVM · VirtualBox · VMware)

You can evaluate the entire platform safely on a single workstation (**8–16 GB RAM**) without touching your real LAN.

### Recommended Lab Topology

```text
         [ Virtual Router / NAT + DHCP (10.10.0.0/24) ]
         Gateway: 10.10.0.1 (KVM/VBox) or 10.10.0.2 (VMware)
         DHCP Range: 10.10.0.50 – 10.10.0.200
                          │
        ┌─────────────────┼─────────────────┐
        │ 1 NIC (static)  │ 1 NIC (DHCP)    │ 1 NIC (DHCP)
   ┌────┴─────────┐ ┌─────┴───────┐   ┌─────┴───────┐
   │    dc01      │ │   wkst-01   │   │   wkst-02   │
   │  Debian 13   │ │ KDE Plasma 6│   │ KDE Plasma 6│
   │  10.10.0.10  │ │ (Arch/Fed.) │   │ (Deb/openS.)│
   └──────────────┘ └─────────────┘   └─────────────┘
```

| VM | OS | vCPU | RAM | Disk | Network |
|---|---|---|---|---|---|
| **`dc01`** | Debian 13 (Trixie), headless | 2 | 2 GB | 25 GB | 1 NIC — static `10.10.0.10/24` |
| **`wkst-01`** | Arch / Fedora / Debian / openSUSE KDE Plasma 6 | 2 | 3 GB | 25 GB | 1 NIC — DHCP on same virtual network |

> **Golden Rule:** Always take a **`clean-base` snapshot** right after base OS installation (before installing Samba AD or joining the domain) so you can reset tests in seconds.

### Option 1: KVM / QEMU (`libvirt` + `virt-manager`) — Automated (~2 min)

Includes ready-to-use scripts (Btrfs `+C` NoCOW and compact qcow2 snapshot friendly):

```bash
# 1. Create NAT+DHCP network 'gpo-v2-net' (10.10.0.1/24, DNS=10.10.0.10) + Debian 13 cloud-init DC (10.10.0.10)
sudo ./tools/vm-lab/lab-dc01.sh up

# 2. Wait for cloud-init to finish and save the clean snapshot (revert anytime with 'reset')
ssh -o StrictHostKeyChecking=accept-new admin@10.10.0.10 "cloud-init status --wait || true"
sudo ./tools/vm-lab/lab-dc01.sh snapshot

# 3. Create any KDE Plasma 6 client connected to 'gpo-v2-net'
sudo ./tools/vm-lab/lab-client.sh create v2-wkst01 /path/to/distro-kde.iso
```

- Direct access from host: `ssh admin@10.10.0.10`, Cockpit `https://10.10.0.10:9090`, GPO API `https://10.10.0.10:8760`.

### Option 2: VirtualBox (Linux / Windows / macOS)

1. Open **File → Tools → Network Manager → NAT Networks → Create**:
   - Name: `gpo-v2-net`, IPv4 Prefix: `10.10.0.0/24`, **Enable DHCP** checked.
   - Add **Port Forwarding** rules so your host browser/SSH can reach `dc01`:
     - `SSH`: Host `127.0.0.1:2222` → Guest `10.10.0.10:22`
     - `Cockpit`: Host `127.0.0.1:9090` → Guest `10.10.0.10:9090`
     - `LabWatch` *(optional)*: Host `127.0.0.1:8443` → Guest `10.10.0.10:8443`
   *(Alternatively, add a second **Host-Only** NIC on `dc01` for direct IP access without port forwarding.)*
2. Attach **Adapter 1** of `dc01` and all KDE clients to **NAT Network → `gpo-v2-net`**.
3. Configure `dc01` with static IP `10.10.0.10/24`, gateway `10.10.0.1`, DNS `1.1.1.1` (the server installer switches DNS to Samba AD automatically).
4. On KDE clients, enable `sshd` and take a snapshot. During domain join, `client/deploy.sh` points NetworkManager DNS directly to `10.10.0.10`.

### Option 3: VMware Workstation / Player / Fusion

1. Open **Virtual Network Editor** (as administrator):
   - Select **VMnet8 (NAT)** (or create a custom NAT network e.g. `VMnet2`), set subnet `10.10.0.0 / 255.255.255.0`, keep **Use local DHCP service** enabled (e.g. range `10.10.0.50 – 10.10.0.200`), and note the NAT gateway IP (VMware defaults to **`10.10.0.2`**).
2. Attach **Network Adapter 1** of `dc01` and all KDE clients to that same `VMnet`.
3. Configure `dc01` with static IP `10.10.0.10/24`, gateway `10.10.0.2`, DNS `1.1.1.1`.
4. Because VMware attaches a host virtual NIC to the NAT network, you reach `dc01` directly from your host at `ssh admin@10.10.0.10` and `https://10.10.0.10:9090`.
5. On KDE clients, enable `sshd` and take a snapshot; `client/deploy.sh` points DNS to `10.10.0.10` during domain join.

> **Testing an Isolated Air-Gapped / Gateway Topology:** On any of the 3 hypervisors, you can also give `dc01` 2 NICs (WAN NAT + Isolated Internal Network / VMware LAN Segment with no hypervisor DHCP) and enable the optional **Kea DHCPv4** + NAT module on `dc01`.

---

## Roadmap, Tests & Status

- [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) — Live milestone progress & cross-machine handoff
- [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — Normative Extension Contract v1 specification
- [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md) — Architecture Decision Record

```bash
# Run core unit & HTTP integration tests (zero external dependencies)
python3 -m unittest discover -s tests -v
```

---

## License

GNU General Public License v3.0 or later ([LICENSE](LICENSE)).
