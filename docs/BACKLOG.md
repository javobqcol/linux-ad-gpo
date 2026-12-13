# Future Ideas & Evaluation Backlog — `linux-ad-gpo`

> Prioritized parking lot for ideas beyond the active milestone and [REVIEW-QUEUE.md](REVIEW-QUEUE.md) (`P0` immediate fixes/UX). Items here are evaluated and agreed before implementation.

## P1 — High Impact (v2.1)

- **Optional GPO Wizard Cockpit Plugin (`gpo-wizard`, see `R-08`):** Self-contained optional Cockpit tab for non-specialist admins with extension-injectable `wizard_presets` via `extensions.d/`.
- **Cockpit Client Deployer & Upgrade Manager (`R-22`):** Thin Cockpit UI over `client/deploy.sh` + `/api/v1/inventory` to onboard workstations, detect installed status/`agent_version`, and push upgrades (ephemeral credentials or dedicated DC SSH key, never stored passwords).
- **Image Fit / Scaling Modes (`R-10`):** Expose consistent image scaling (*Fill*, *Fit*, *Center*, *Stretch*, *Tile*) + full revert-to-default across the login screen (any DM: SDDM, `plasma-login-manager`, GDM), Plasma desktop wallpaper, and lockscreen.
- **Display Manager Abstraction (`plasma-login-manager` & GDM):** Keep login-screen GPOs (wallpaper, scaling, branding) and password-expiry handling DM-agnostic. Add native `/etc/plasmalogin.conf.d/` support once upstream KDE resolves `#515108` (hide user list / username+password input for AD fleets) and `plasma-login-manager#49` (`PAM_NEW_AUTHTOK_REQD`), and `/etc/dconf/db/gdm.d/` alongside the GNOME backend (GDM already handles `PAM_NEW_AUTHTOK_REQD` natively via PAM/SSSD).
- **Decoupled Samba Shares & Kerberized NFSv4 (`R-11`):**
  - Prefer native **Kerberized NFSv4 (`sec=krb5`/`krb5i`)** for Linux-to-Linux shares (no `smb.conf` mutation, kernel-native, reuses AD Kerberos) while keeping SMB3 support for mixed/existing shares.
  - For small orgs serving SMB from the DC, keep `smb.conf` untouched using `include = /etc/samba/shares.conf` (generated from `/etc/samba/shares.d/*.conf` for confined `/srv/samba/shares/<name>`, clean backups, painless migration).
- **Printers (CUPS) GPO & Simple Native Quotas:** Machine-scope `printers` GPO deploying driverless IPP Everywhere queues via `lpadmin` (decoupled by URI — works on DC, dedicated print server, or container, zero tattooing on unlink) + optional central CUPS queue management using native `job-page-limit` / `job-quota-period` and AD group ACLs (`-u allow:@group`).
- **User Profile Photos (`thumbnailPhoto` in AD):** Upload/crop user avatar photos in Cockpit `ad-directory` (stored in standard AD `thumbnailPhoto`) and sync automatically to `~/.face.icon` / AccountsService for Plasma 6, SDDM, and extension portals.

## P2 — Scale & Enterprise (v2.2)

- **Bootloader (GRUB) GPO (Machine scope):** Configurable `GRUB_TIMEOUT` (e.g. `0`/hidden for kiosks), text vs. `gfxterm`, and corporate background reusing the Cockpit wallpaper library (with hash-guarded `grub-mkconfig`).
- **Multi-DC High Availability (`dc02`):** Secondary Samba 4 AD DC installer module, SYSVOL replication, and Multi-DC failover probing in SDDM greeter (`healthUrls` array).
- **Folder Redirection (Core GPO):** Basic Windows-style Folder Redirection (`Documents`, `Desktop`, etc. to network storage) as the reliable core default.
- **GNOME Desktop Backend:** Optional `client/agent/gnome_dconf.py` translating the existing desktop-agnostic GPO rules into per-user reversible `dconf` profiles + locks.
- **Samba `usershares` GPO:** Policy controlling whether desktop users are allowed to create local Samba `usershares` (e.g. from Dolphin).

## P3 — Future / Optional (v3.0+)

- **Selective Windows AD GPO Interop (SYSVOL):** Evaluate reading safe, portable Windows AD policies (e.g. drive/SMB mappings, browser policies, proxy, basic wallpaper/lock timeout) on Linux — with strict precedence: **`linux-ad-gpo` native policies always override Windows GPOs**.
- **Optional Roaming Profiles (Core GPO):** Full roaming profile mode (kept strictly optional with clear caveats about network dependency).
- **Optional Network Infrastructure Modules:** `BIND9_DLZ` DNS backend option, Kea DHCPv4 + DDNS, FreeRADIUS 802.1X, and local Pacman/Flatpak cache mirrors.
