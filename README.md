# linux-ad-gpo

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Release: v2.2.0](https://img.shields.io/badge/Release-v2.2.0-0066CC.svg)](#honest-scope--v22-roadmap)
[![Server: Debian 13](https://img.shields.io/badge/Server-Debian%2013%20Trixie-A81D33.svg)](#architecture)
[![Clients: Multi-Distro KDE & GNOME](https://img.shields.io/badge/Clients-Arch%20%7C%20Fedora%20%7C%20Debian%20%7C%20openSUSE-1793D1.svg)](#multi-distro-client-support)
[![Contract: Extension v1](https://img.shields.io/badge/Extension%20Contract-v1.0-2ea44f.svg)](docs/CONTRACT-V1.md)

> **Open-source Samba 4 Active Directory + Linux Group Policy (GPO) management platform for multi-distro Linux desktop fleets (KDE Plasma 6 and GNOME) — 100 % domain-agnostic, self-hosted, and extensible by contract.**
>
> *Versión en español: [README.es.md](README.es.md)*

---

## Table of Contents

1. [Why `linux-ad-gpo` Exists](#why-linux-ad-gpo-exists)
2. [Architecture](#architecture)
3. [What `v2.2.0` Delivers](#what-v220-delivers)
4. [Quick Start (3 Commands)](#quick-start-3-commands)
5. [Desktop Support Matrix (KDE Plasma 6 & GNOME)](#desktop-support-matrix-kde-plasma-6--gnome)
6. [Networking, DNS & Service Discovery](#networking-dns--service-discovery)
7. [Open Extension Platform (`Contract v1`)](#open-extension-platform-contract-v1)
8. [CLI Tools, Ports, Paths & Systemd](#cli-tools-ports-paths--systemd)
9. [Testing in Virtual Machines (KVM · VirtualBox · VMware)](#testing-in-virtual-machines-kvm--virtualbox--vmware)
10. [Honest Scope & v2.2 Roadmap](#honest-scope--v22-roadmap)
11. [Tests & License](#tests--license)

---

## Why `linux-ad-gpo` Exists

Linux has mature directory servers (Samba 4 AD, FreeIPA), yet organizations running Linux desktop fleets still lack a clean, lightweight, open-source equivalent to **Active Directory + Group Policy Management (GPMC)** across multiple desktop distributions.

**`linux-ad-gpo`** provides that layer with zero vendor lock-in and zero domain-specific assumptions:

- **100 % domain-agnostic:** Fits enterprises, offices, universities, libraries, public agencies, and schools with no hardcoded OUs or roles.
- **Real AD inheritance:** Evaluates actual Active Directory Distinguished Names (`sam.ldb`) and **SYSVOL** policies across nested OUs, recursive AD groups, and individual computers/users.
- **Zero tattooing:** Policies are applied exclusively through reversible OS/DE drop-ins (`xdg-layers.d/`, `dconf/db/gpo.d/`, `sudoers.d/`, CUPS managed queues, kernel bind mounts, AccountsService). Unlink or disable a GPO and the workstation reverts cleanly.
- **Extensible open platform:** Exposes a versioned [Extension Contract v1](docs/CONTRACT-V1.md) so specialized tools (such as [`aulawatch`](https://github.com/javobqcol/aulawatch) for classroom monitoring, remote support, CMDB, or SIEM) integrate cleanly without modifying core code.

---

## Screenshots

![Cockpit Client Deploy & Multi-Distro Fleet](docs/screenshots/client-deploy.png)
*Cockpit `client-deploy`: live multi-distro fleet (Arch Linux, Fedora 45, Debian 13, openSUSE Tumbleweed, GNOME), DC SSH key, and Contract v1 extension deploy hook.*

![Cockpit Linux GPO Wizard](docs/screenshots/gpo-wizard.png)
*Cockpit `gpo-wizard`: guided 5-step policy creator with neutral presets and Contract v1 extension presets.*

<details>
<summary><strong>Full-page Linux GPO Console screenshots (Machine &amp; User scopes)</strong></summary>

![Linux GPO Console — Machine Scope](docs/screenshots/gpo-console-machine.png)
*Machine Configuration: power/security, KDE-specific Baloo, AD `sudo` groups, CUPS IPP Everywhere printers, declarative Flatpak, SDDM visuals, links, live 6-host inventory, addons, and registered extensions.*

![Linux GPO Console — User Scope](docs/screenshots/gpo-console-user.png)
*User Configuration: common KDE & GNOME controls, KDE Kiosk/KCMs, Chrome/Brave/Edge/Firefox policies, wallpapers, SMB3/NFSv4 shares, and kernel bind-mount Folder Redirection.*

</details>

---

## Architecture

```mermaid
flowchart TB
    subgraph CORE["linux-ad-gpo Core Platform (Debian 13 — 100% Neutral)"]
        direction TB
        AD["Samba 4 AD DC<br/>LDAP/LDAPS · Kerberos · Internal DNS :53 · SYSVOL · Chrony NTP"]
        API["linux-ad-gpo-api (HTTPS :8760)<br/>DN/OU GPO Engine · Inventory · Wallpapers · AD Avatars · Directory"]
        SEC["Security & Audit Layer<br/>Internal CA (pki/ca.pem) · Scoped Tokens (tokens.d/) · Audit JSONL"]
        UI["Cockpit Web UI (:9090, PatternFly 6, EN/ES)<br/>Core: ad-directory · plasma-gpo<br/>Optional Addons: gpo-wizard · client-deploy"]
        AD <--> API
        SEC --> API
        AD <--> UI
        API <--> UI
    end

    subgraph EXTS["Extension Ecosystem (Extension Contract v1)"]
        direction TB
        EXT1["Extension #1: aulawatch<br/>Multi-Room Classroom Monitoring + noVNC + HTTPS Teacher Portal (:8443)"]
        EXTN["External Extensions<br/>Remote Support · Asset/CMDB · Print Quota · SIEM"]
    end

    subgraph CLIENTS["Multi-Distro Linux Workstations (KDE Plasma 6 & GNOME)"]
        direction TB
        SSSD["SSSD (explicit ad_server + dyndns_update=True + Avahi *.local)"]
        AGENT["linux-ad-gpo-agent (PAM + 30s timer + idle Flatpak worker)<br/>Contract v1 *.d/ hooks: xdg-layers.d · firefox-policies.d · guards · polkit · inventory.d"]
        EXTAG["Optional Extension Agents<br/>Compose via *.d/ hooks with zero file collisions"]
    end

    EXT1 -- "HTTPS + extension:read token" --> API
    EXTN -. "Contract v1" .-> API
    SSSD <--> AD
    AGENT -- "HTTPS + agent token" --> API
    EXTAG -. "Client *.d/ hooks" .-> AGENT
```

---

## What `v2.2.0` Delivers

### 1. Cockpit Web Administration (`https://<dc>:9090`, EN/ES, Light/Dark PatternFly 6)
- **`ad-directory` (Core):** Full Active Directory management — Users, Groups, OUs, Computers (move OU, enable/disable with real host quarantine, delete), CSV/Excel Bulk Import, Password Policy, RFC2307 `uidNumber`/`gidNumber`, `userWorkstations`, and **AD User Profile Photos (`thumbnailPhoto`)** with browser-side 256×256 JPEG square crop.
- **`plasma-gpo` (Core):** Hierarchical GPO editor (`Machine` and `User` scopes, 3-state `Enabled` / `Disabled` / `Unset` inheritance, live Flathub app catalog search, wallpaper library with *Fill / Fit / Center / Stretch* scaling, fleet inventory, and Registered Extensions status).
- **`gpo-wizard` (Optional Addon):** Guided starter-policy generator (also loads `wizard_presets` declared by installed Contract v1 extensions).
- **`client-deploy` (Optional Addon):** Remote SSH fleet deployer & upgrade manager with on-demand LAN SSH/mDNS discovery, key-only `linux-ad-gpo-deploy` service account, multi-select batch updates (*Queue All Online*), 25-row fleet pagination, and Contract v1 `client_deploy` checkboxes for extensions.

### 2. AD-Native Policy Engine & Workstation Agent
Deterministic precedence:
1. **Machine scope:** `Root OU → … → Leaf OU → Computer Group → Computer`
2. **User scope:** `Root OU → … → Leaf OU → User Group → User`

Declarative policy domains enforced with zero-tattooing revert:
- **KDE Plasma 6 Kiosk & UX:** Reversible per-user XDG overlays (`kdeglobals` with `[$i]`), `kscreenlockerrc`, hidden `.desktop` entries, SDDM theme presets (`dark` / `light` / `split`) & wallpapers, live desktop wallpaper apply without logout.
- **Native GNOME `dconf` Backend:** Auto-detected `/etc/dconf/db/gpo.d/` locks & wallpapers (zero-overhead no-op on pure KDE machines); respects existing GDM on GNOME hosts.
- **Managed Browsers:** Enterprise policies for Google Chrome, Chromium, **Brave**, **Microsoft Edge**, Mozilla Firefox / Firefox ESR / LibreWolf (URL blocklist/allowlist, incognito, DevTools, extensions, DoH, SafeSearch, homepage, managed bookmarks, Epiphany hide on browser restriction).
- **Declarative AD `sudo` Groups (`scope: "machine"`):** Writes `0440 root:root` `/etc/sudoers.d/50-linux-ad-gpo` strictly validated with `visudo -cf` before atomic replace.
- **Printers — CUPS IPP Everywhere (`scope: "machine"`):** Driverless IPP/IPPS/Socket/LPD queues with default printer support and clean removal of only GPO-managed queues on unlink.
- **SMB3 / Kerberized NFSv4 Shares & Kernel Bind-Mount Folder Redirection (`scope: "user"`):**
  - Decoupled Samba shares on DC (`linux-ad-gpo-share` with POSIX + NTACL inheritance) or any external SMB/NFS file server.
  - Selective Folder Redirection (`Desktop`, `Documents`, `Downloads`, `Pictures`, `Music`, `Videos`) via **kernel `mount --bind`** onto each user's real localized XDG directory (`~/Documents` or `~/Documentos`) — works transparently across Dolphin, GNOME Files, Flatpak, LibreOffice, browsers, and CLI, with automatic offline fallback and unmount revert.
- **AD Profile Photos (`thumbnailPhoto`):** Served via `GET /api/v1/users/<user>/photo` (`ETag` + `user_photo_sha256`) and synced via AccountsService D-Bus (`SetIconFile`) + `~/.face.icon` across Plasma 6, GNOME, and GDM.
- **Declarative Flatpak Apps (`scope: "machine"`):** Cross-distro `install` / `absent` / `unset` executed asynchronously at idle priority (`linux-ad-gpo-flatpak.service`).
- **System, Quarantine, Security & Power:** `faillock`, anti-sleep, Bluetooth disable, Polkit USB mass-storage lock, scheduled daily poweroff, 3-state logon scripts, expired-password change on SDDM/GDM, real AD host quarantine (terminates active AD sessions + wipes SSSD offline cache), internal CA HTTPS `:8760`, SHA-256 role-scoped tokens (`tokens.d/`), and `audit.jsonl`.

---

## Quick Start (3 Commands)

### 1. Server Installation (Debian 13 Trixie)

```bash
git clone https://github.com/javobqcol/linux-ad-gpo.git
sudo ./linux-ad-gpo/server/install.sh
# Use --lang es for Spanish interactive installer
```

> **Existing Samba 4 AD DC?** `server/install.sh` detects `/var/lib/samba/private/sam.ldb`, preserves your entire existing AD directory untouched, and starts with an empty policy store until you link GPOs in Cockpit.

### 2. Optional Cockpit Addons & External Extensions

```bash
# Enable optional Cockpit addons (or toggle them directly inside Cockpit)
sudo linux-ad-gpo-addon enable gpo-wizard
sudo linux-ad-gpo-addon enable client-deploy

# Optional: install any Contract v1 extension (e.g. aulawatch for classrooms)
sudo linux-ad-gpo-ext install https://github.com/javobqcol/aulawatch.git
```

### 3. Optional: Create Per-User Share for Folder Redirection

> **Never** use `--mode rw` for `[Users]` — always use `--mode per-user` (strict CREATOR-OWNER isolation). See [docs/SHARES-AND-BACKUP.md](docs/SHARES-AND-BACKUP.md) for Folder Redirection and zero-shell Compressed HTTPS Backup.

```bash
sudo linux-ad-gpo-share add Users --mode per-user --group "Domain Users" --comment "Per-user folders"
sudo linux-ad-gpo-share list
```

### 4. Deploy Workstations (Cockpit UI or CLI)

Either use **Cockpit (`https://<DC-IP>:9090`) → Client Deploy** (*Discover on LAN* → select machines → *Run Deployment*), or run from CLI:

```bash
./client/deploy.sh --fetch-creds
./client/deploy.sh --host 10.0.10.50,10.0.10.51 --ssh-user admin --tasks ad-join,base,agent,ssh-key
```

---

## Desktop Support Matrix (KDE Plasma 6 & GNOME)

Verified live across **Arch Linux**, **Fedora (SELinux Enforcing)**, **Debian 13 / Kubuntu**, and **openSUSE Tumbleweed**:

- **KDE Plasma 6 + SDDM:** Tier-1 full support (Kiosk XDG overlays, KCM locks, SDDM theme/wallpaper, desktop/lockscreen wallpapers, expired password change, browsers, shares, bind-mount folder redirection, `sudo_groups`, CUPS, Flatpak, AD profile photos).
- **GNOME + GDM:** Clean native support via `/etc/dconf/db/gpo.d/` + GDM preserved (desktop/lockscreen wallpapers, scaling, lock-settings, browsers, shares, bind-mount folder redirection, `sudo_groups`, CUPS, Flatpak, AD profile photos, PAM expired password change).

See the complete, honest rule-by-rule breakdown in [docs/DE-SUPPORT-MATRIX.md](docs/DE-SUPPORT-MATRIX.md).

---

## Networking, DNS & Service Discovery

1. **Authoritative AD Internal DNS (Samba 4):** Serves `:53` for your AD realm (`.local` is rejected) with upstream forwarder and automatic reverse DNS zone creation.
2. **Automatic Workstation DNS (`dyndns_update = True`):** SSSD registers each workstation's `A` and `PTR` records via Kerberos GSS-TSIG (`ad_server` explicit for `c-ares 1.34+`), compatible with any external DHCP router (MikroTik, pfSense, Ubiquiti, Cisco, libvirt).
3. **Avahi / mDNS (`*.local`):** Kept active across DC and workstations so network printers and non-domain appliances resolve cleanly on the LAN.
4. **Central MAC Inventory:** Reported by agents via `POST /api/v1/inventory` for Wake-on-LAN and CMDB extensions.

---

## Open Extension Platform (`Contract v1`)

`linux-ad-gpo` never references downstream products in core code. Extensions plug in exclusively through [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md):

| Layer | Extension Interface | Behavior |
|---|---|---|
| **Server Discovery** | `/etc/linux-ad-gpo/server.conf` + `/etc/linux-ad-gpo/pki/ca.pem` | Read-only domain, DC, API, and CA discovery |
| **Server Registry** | `/etc/linux-ad-gpo/extensions.d/<ext>.json` + `linux-ad-gpo-ext` | Extension metadata, health check, `wizard_presets`, `client_deploy` hook |
| **Core REST API** | `GET /api/v1/{directory/*,inventory,extensions,users/<u\>/photo}` | Scoped `extension:read` access |
| **Client XDG Layers** | `/etc/linux-ad-gpo/xdg-layers.d/*.conf` | Priority-ordered Plasma 6 overlays (`20-ext` above `50-core`) |
| **Client Browsers** | Chrome `managed/*.json` + `/run/linux-ad-gpo/firefox-policies.d/*.json` | Atomic drop-in browser policy merge |
| **Client Exec Guards** | `/run/linux-ad-gpo/guards/$USER/<app>.<owner>` | Non-destructive reversible app wrappers (`*.core`, `*.<ext>`) |
| **Client Polkit** | `/etc/polkit-1/rules.d/20-<ext>-*.rules` ahead of `49-linux-ad-gpo-*` | Clean fallthrough USB/device authorization |
| **Client Inventory** | `/run/linux-ad-gpo/inventory.d/<ext>.json` | Extension telemetry merged under `extensions{}` |

- **Reference Extension #1:** [`aulawatch`](https://github.com/javobqcol/aulawatch) — multi-room classroom monitoring, exam/attention modes, noVNC remote control, and standalone HTTPS Teacher Portal (`:8443`).

---

## CLI Tools, Ports, Paths & Systemd

All CLIs provide `--help` with examples, and the server installs **`man linux-ad-gpo(8)`** (plus aliases for every `linux-ad-gpo-*` command):

| Command | Purpose |
|---|---|
| `linux-ad-gpo-token` | Create, list, and revoke SHA-256 role-scoped API tokens (`agent`, `extension:read`, `admin`) |
| `linux-ad-gpo-share` | Manage decoupled Samba shares under `/etc/samba/shares.d/` with POSIX + NTACL inheritance |
| `linux-ad-gpo-addon` | Enable/disable optional Cockpit addons (`gpo-wizard`, `client-deploy`) |
| `linux-ad-gpo-ext` | List, check health, install, and cleanly uninstall Contract v1 extensions |
| `linux-ad-gpo-sync` | Run workstation GPO sync (`--pam`, `--merge-firefox`, `--flatpak`, `--check-usb`) |
| `tools/verify-gpo.py` | Automated on-host policy compliance verifier (`--json`) |

| Component | Ports / Paths / Units |
|---|---|
| **Samba 4 AD DC** | DNS `53`, Kerberos `88`, NTP `123`, LDAP `389`, SMB `445`, LDAPS `636` · `samba-ad-dc.service`, `chrony.service` |
| **Core REST API** | HTTPS `8760/tcp` · `/opt/linux-ad-gpo/server/api/`, `/etc/linux-ad-gpo/` · `linux-ad-gpo-api.service` |
| **Cockpit Admin UI** | HTTPS `9090/tcp` · `/usr/share/cockpit/{ad-directory,plasma-gpo}/`, `/opt/linux-ad-gpo/cockpit-addons/` · `cockpit.socket` |
| **Policy & Data Store** | `/var/lib/samba/sysvol/<DOMAIN>/linux-gpo/`, `/var/lib/linux-ad-gpo/inventory/`, `/srv/samba/wallpapers/`, `/var/log/linux-ad-gpo/audit.jsonl` |
| **Client Agent** | `/etc/linux-ad-gpo/`, `/usr/local/lib/linux-ad-gpo/`, `/run/linux-ad-gpo/`, `/var/cache/linux-ad-gpo/` · `linux-ad-gpo-sync.{service,timer}`, `linux-ad-gpo-flatpak.service` |

---

## Testing in Virtual Machines (KVM · VirtualBox · VMware)

Evaluate the entire platform safely on a single workstation (**8–16 GB RAM**) without touching your production LAN:

```text
         [ Virtual Router / NAT + DHCP (10.10.0.0/24) ]
         Gateway: 10.10.0.1 (KVM/VBox) or 10.10.0.2 (VMware)
                          │
        ┌─────────────────┼─────────────────┐
        │ 1 NIC (static)  │ 1 NIC (DHCP)    │ 1 NIC (DHCP)
   ┌────┴─────────┐ ┌─────┴───────┐   ┌─────┴───────┐
   │    dc01      │ │   wkst-01   │   │   wkst-02   │
   │  Debian 13   │ │ KDE/GNOME   │   │ KDE/GNOME   │
   │  10.10.0.10  │ │ (Arch/Fed.) │   │ (Deb/openS.)│
   └──────────────┘ └─────────────┘   └─────────────┘
```

### Option 1: KVM / QEMU (`libvirt`) — Automated (~2 min)

```bash
# 1. Provision NAT+DHCP network 'gpo-v2-net' + Debian 13 cloud-init DC (10.10.0.10)
sudo ./tools/vm-lab/lab-dc01.sh up

# 2. Save a clean snapshot (revert anytime with 'reset')
ssh -o StrictHostKeyChecking=accept-new admin@10.10.0.10 "cloud-init status --wait || true"
sudo ./tools/vm-lab/lab-dc01.sh snapshot

# 3. Create any Linux desktop client on 'gpo-v2-net'
sudo ./tools/vm-lab/lab-client.sh create v2-wkst01 /path/to/distro.iso
```

### Option 2: VirtualBox

1. **Create a NAT Network:** *File → Tools → Network Manager → NAT Networks → Create*
   - Name: `gpo-v2-net`, CIDR: `10.10.0.0/24`, **Enable DHCP** (gateway `10.10.0.1`).
   - Add port forwarding if connecting from the host: TCP `9090 → 10.10.0.10:9090` (Cockpit), `8760 → 10.10.0.10:8760` (Core API), `8443 → 10.10.0.10:8443` (optional AulaWatch).
2. **Create `dc01` (Debian 13 Trixie):** 2 vCPU, 2–4 GB RAM, 30 GB disk, adapter attached to **NAT Network (`gpo-v2-net`)**.
   - Set static IP `10.10.0.10/24`, gateway `10.10.0.1`, DNS `1.1.1.1` (Samba takes over local DNS after install).
   - Take snapshot `clean-base`, then run `sudo ./server/install.sh`.
3. **Create clients (KDE Plasma 6 / GNOME):** 2+ vCPU, 4 GB RAM, 30+ GB disk, adapter on **`gpo-v2-net`** (DHCP).
   - Enable `sshd` (`sudo systemctl enable --now ssh` / `sshd`) and verify ping to `10.10.0.10`.
   - Set VM DNS to `10.10.0.10` (or configure DHCP option 6 on the lab network) before running `client/deploy.sh`.
   - Take snapshot `clean-base` so you can retest deployments anytime.

### Option 3: VMware Workstation / Player / ESXi

1. **Create an isolated NAT Virtual Network:** *Edit → Virtual Network Editor → Add Network* (e.g. `VMnet10`):
   - Subnet IP: `10.10.0.0`, Mask: `255.255.255.0`, **NAT enabled** (VMware gateway is typically `10.10.0.2`), **DHCP enabled** (range `10.10.0.100–200`).
   - In *NAT Settings*, optionally forward host ports `9090`, `8760`, and `8443` to `10.10.0.10`.
2. **Create `dc01` (Debian 13 Trixie):** 2 vCPU, 2–4 GB RAM, 30 GB disk, NIC attached to **`VMnet10`**.
   - Assign static IP `10.10.0.10/24`, gateway `10.10.0.2`, initial DNS `1.1.1.1`.
   - Take snapshot `clean-base` and run `sudo ./server/install.sh`.
3. **Create desktop clients:** 2+ vCPU, 4 GB RAM, 30+ GB disk, NIC attached to **`VMnet10`** (DHCP).
   - Install `openssh-server`, enable `sshd`, disable Secure Boot only if your chosen distro requires unsigned modules, and install `open-vm-tools-desktop` for clean resizing/clipboard.
   - Take snapshot `clean-base` and deploy via Cockpit **Client Deploy** (`:9090`) or `./client/deploy.sh`.

> **Tip:** Disable any host VPN or conflicting `10.10.0.0/24` route before testing AD DNS resolution from the host browser.

---

## Honest Scope & v2.2 Roadmap

What `v2.2.0` intentionally does **not** include yet (tracked in [docs/BACKLOG.md](docs/BACKLOG.md)):
- **`plasma-login-manager`:** SDDM remains the KDE login manager until upstream KDE resolves `#515108` (hide user list for AD fleets) and `#49` (`PAM_NEW_AUTHTOK_REQD`).
- **GDM login wallpaper:** Upstream GNOME Shell does not expose a supported `dconf` login-background key without patching system GResources; `linux-ad-gpo` intentionally avoids fragile binary hacks.
- **Multi-Role Installer (`--role additional-dc` & `--role fileserver`):** Planned for `v2.2` — joins an additional peer AD DC (with SYSVOL + `idmap.ldb` sync) or a dedicated Samba + `winbind` domain member file server (the client agent already supports multi-DC failover via `DC_SERVERS`, and GPOs already mount external SMB/NFS file servers).
- **Async Offline Folder Sync ("Roaming Light"):** Planned for `v2.2` for unstable Wi-Fi deployments where live SMB3/NFSv4 mounts are impractical.

---

## Tests & License

- [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) — Current status & verification commands
- [docs/SHARES-AND-BACKUP.md](docs/SHARES-AND-BACKUP.md) — Samba shares (`--mode per-user`), Folder Redirection & Compressed HTTPS Backup
- [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — Extension Contract v1 specification
- [docs/DE-SUPPORT-MATRIX.md](docs/DE-SUPPORT-MATRIX.md) — KDE Plasma 6 vs. GNOME policy matrix
- [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md) — Architecture Decision Record

```bash
# Run all 91 unit & HTTP integration tests (zero external dependencies)
python3 -m unittest discover -s tests -v
```

Licensed under the **GNU General Public License v3.0 or later** ([LICENSE](LICENSE)).
