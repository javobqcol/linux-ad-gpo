# Future Ideas & Evaluation Backlog — `linux-ad-gpo`

> Prioritized parking lot for ideas beyond the active milestone and [REVIEW-QUEUE.md](REVIEW-QUEUE.md) (`P0` immediate fixes/UX). Items here are evaluated and agreed before implementation.

## P1 — High Impact (v2.1)

- ~~**Optional GPO Wizard Cockpit Plugin (`gpo-wizard`, `R-08`):**~~ **Done** — staged as opt-in Cockpit addon (`linux-ad-gpo-addon enable gpo-wizard`).
- ~~**Cockpit Client Deployer & Upgrade Manager (`R-22`):**~~ **Done** — staged as opt-in Cockpit addon (`linux-ad-gpo-addon enable client-deploy`).
- ~~**Image Fit / Scaling Modes (`R-10`):**~~ **Done** — *Fill*, *Fit*, *Center*, *Stretch* + dark `#0f172a` fill + full revert across SDDM, Plasma 6, lockscreen, and GNOME `dconf`.
- ~~**Decoupled Samba Shares & Kerberized NFSv4 (`R-11`):**~~ **Done** — pure AD DC `smb.conf` + `include = /etc/samba/shares.conf`, `linux-ad-gpo-share` CLI with POSIX+NTACL inheritance, and Kerberized NFSv4 (`sec=krb5/krb5i/krb5p`).
- ~~**GNOME Desktop Backend (`gnome_dconf.py`):**~~ **Done** — native `/etc/dconf/db/gpo.d/` + locks + `dconf update` auto-detected on GNOME hosts (automatic no-op on KDE-only hosts).
- ~~**Declarative AD `sudo` Groups GPO (`sudo_groups`, Machine scope):**~~ **Done** — Machine-only `sudo_groups_enabled` + `sudo_groups` (`[{"group", "nopasswd"}]`) in `gpo_engine.py` & Cockpit `plasma-gpo` (AD group selector + optional `NOPASSWD` off by default); workstation agent writes `0440 root:root` `/etc/sudoers.d/50-linux-ad-gpo` (SSSD lowercase + space-escaped `%group`) strictly validated via `visudo -cf` before atomic replace, with zero-tattooing revert on disable/unlink.
- **Folder Redirection (Core GPO):** Selective Windows-style Folder Redirection (`Documents`, `Desktop`, `Pictures`, etc.) via official freedesktop XDG `user-dirs.dirs` over Kerberized NFSv4/SMB3, keeping `~/.config` and caches local with clean offline fallback (never mutating `smb.conf`).
- **LAN Discovery & Fleet Scale UX (`client-deploy` & `plasma-gpo` for 30–100+ hosts):** On-demand *Discover on LAN* button in `client-deploy` (fast stdlib parallel TCP `:22` scan of local DC subnet + `avahi-browse` hostname enrichment, zero extra daemon/nmap) highlighting unjoined/undeployed hosts at the top with a distinct status badge/color, plus search/filter by status/OU and pagination/virtual scroll across fleet tables for 30–100+ workstations.
- **Contract v1 Extension Client Deploy Hook (`client_deploy` in `extensions.d/*.json`):** Allow registered extensions to declare an optional root-owned `client_deploy` block (`script` under `/opt/<ext-id>/`, `label`, `default_tasks`) so Cockpit `client-deploy` dynamically adds per-extension checkboxes and reuses the same hosts, `linux-ad-gpo-deploy` SSH key, and ephemeral credentials with zero Core coupling.
- **Display Manager Abstraction (`plasma-login-manager` & GDM):** Keep login-screen GPOs (wallpaper, scaling, branding) and password-expiry handling DM-agnostic. Add native `/etc/plasmalogin.conf.d/` support once upstream KDE resolves `#515108` (hide user list / username+password input for AD fleets) and `plasma-login-manager#49` (`PAM_NEW_AUTHTOK_REQD`), and `/etc/dconf/db/gdm.d/` for GDM login screen branding (GDM already handles `PAM_NEW_AUTHTOK_REQD` natively via PAM/SSSD).
- **Printers (CUPS) GPO & Simple Native Quotas:** Machine-scope `printers` GPO deploying driverless IPP Everywhere queues via `lpadmin` (decoupled by URI — works on DC, dedicated print server, or container, zero tattooing on unlink) + optional central CUPS queue management using native `job-page-limit` / `job-quota-period` and AD group ACLs (`-u allow:@group`).
- **User Profile Photos (`thumbnailPhoto` in AD):** Upload/crop user avatar photos in Cockpit `ad-directory` (stored in standard AD `thumbnailPhoto`) and sync automatically to `~/.face.icon` / AccountsService for Plasma 6, SDDM, and extension portals.

## P2 — Scale & Enterprise (v2.2)

- **Bootloader (GRUB) GPO (Machine scope):** Configurable `GRUB_TIMEOUT` (e.g. `0`/hidden for kiosks), text vs. `gfxterm`, and corporate background reusing the Cockpit wallpaper library (with hash-guarded `grub-mkconfig`).
- **Multi-DC High Availability (`dc02`):** Secondary Samba 4 AD DC installer module, SYSVOL replication, and Multi-DC failover probing in SDDM greeter (`healthUrls` array).
- **Samba `usershares` GPO:** Policy controlling whether desktop users are allowed to create local Samba `usershares` (e.g. from Dolphin).

## P3 — Future / Optional (v3.0+)

- **Selective Windows AD GPO Interop (SYSVOL):** Evaluate reading safe, portable Windows AD policies (e.g. drive/SMB mappings, browser policies, proxy, basic wallpaper/lock timeout) on Linux — with strict precedence: **`linux-ad-gpo` native policies always override Windows GPOs**.
- **Optional Roaming Profiles (Core GPO):** Full roaming profile mode (kept strictly optional with clear caveats about network dependency).
- **Optional Network Infrastructure Modules:** `BIND9_DLZ` DNS backend option, Kea DHCPv4 + DDNS, FreeRADIUS 802.1X, and local Pacman/Flatpak cache mirrors.
