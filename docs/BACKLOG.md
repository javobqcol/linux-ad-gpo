# Future Ideas & Evaluation Backlog — `linux-ad-gpo`

> Prioritized parking lot for ideas beyond the active milestone and [REVIEW-QUEUE.md](REVIEW-QUEUE.md) (`P0` immediate fixes/UX). Items here are evaluated and agreed before implementation.

## P1 — High Impact (v2.1)

- ~~**Optional GPO Wizard Cockpit Plugin (`gpo-wizard`, `R-08`):**~~ **Done** — staged as opt-in Cockpit addon (`linux-ad-gpo-addon enable gpo-wizard`).
- ~~**Cockpit Client Deployer & Upgrade Manager (`R-22`):**~~ **Done** — staged as opt-in Cockpit addon (`linux-ad-gpo-addon enable client-deploy`).
- ~~**Image Fit / Scaling Modes (`R-10`):**~~ **Done** — *Fill*, *Fit*, *Center*, *Stretch* + dark `#0f172a` fill + full revert across SDDM, Plasma 6, lockscreen, and GNOME `dconf`.
- ~~**Decoupled Samba Shares & Kerberized NFSv4 (`R-11`):**~~ **Done** — pure AD DC `smb.conf` + `include = /etc/samba/shares.conf`, `linux-ad-gpo-share` CLI with POSIX+NTACL inheritance, and Kerberized NFSv4 (`sec=krb5/krb5i/krb5p`).
- ~~**GNOME Desktop Backend (`gnome_dconf.py`):**~~ **Done** — native `/etc/dconf/db/gpo.d/` + locks + `dconf update` auto-detected on GNOME hosts (automatic no-op on KDE-only hosts).
- ~~**Declarative AD `sudo` Groups GPO (`sudo_groups`, Machine scope):**~~ **Done** — Machine-only `sudo_groups_enabled` + `sudo_groups` (`[{"group", "nopasswd"}]`) in `gpo_engine.py` & Cockpit `plasma-gpo` (AD group selector + optional `NOPASSWD` off by default); workstation agent writes `0440 root:root` `/etc/sudoers.d/50-linux-ad-gpo` (SSSD lowercase + space-escaped `%group`) strictly validated via `visudo -cf` before atomic replace, with zero-tattooing revert on disable/unlink.
- ~~**Folder Redirection (Core GPO):**~~ **Done** — Selective XDG `folder_redirection_enabled` + `folder_redirection_share` + `folder_redirection_folders` (`DESKTOP`/`DOCUMENTS`/`DOWNLOAD`/`PICTURES`/`MUSIC`/`VIDEOS`) + `folder_redirection_per_user_subdir` in `gpo_engine.py`, Cockpit `plasma-gpo` (EN/ES), and `client/agent/folder_redirection.py` (`~/.config/user-dirs.dirs` pointing into mounted `~/Shares/<share>`, keeping `~/.config`/`~/.cache` local, with automatic offline fallback & zero-tattooing snapshot revert).
- ~~**LAN Discovery & Fleet Scale UX (`client-deploy` & `plasma-gpo` for 30–100+ hosts):**~~ **Done** — On-demand *Discover on LAN* (`client-deploy` parallel TCP `:22` + Avahi, unmanaged hosts first in red highlight), priority-sorted fleet table (`not_installed` → `outdated` → `up_to_date`), live search/status filter, status counters, and 25-row pagination.
- ~~**Contract v1 Extension Client Deploy Hook (`client_deploy` in `extensions.d/*.json`):**~~ **Done** — `client-deploy` dynamically discovers root-owned extension deploy scripts under `/opt/<ext-id>/`, exposes per-extension checkboxes in Cockpit, and runs them with the same hosts, `linux-ad-gpo-deploy` SSH key, and ephemeral credentials (implemented by `labwatch`).
- **Display Manager Abstraction (`plasma-login-manager` & GDM):** Keep login-screen GPOs (wallpaper, scaling, branding) and password-expiry handling DM-agnostic. Add native `/etc/plasmalogin.conf.d/` support once upstream KDE resolves `#515108` (hide user list / username+password input for AD fleets) and `plasma-login-manager#49` (`PAM_NEW_AUTHTOK_REQD`), and `/etc/dconf/db/gdm.d/` for GDM login screen branding (GDM already handles `PAM_NEW_AUTHTOK_REQD` natively via PAM/SSSD).
- ~~**Printers (CUPS) GPO & Simple Native Quotas:**~~ **Done (IPP Everywhere queues)** — Machine-scope `printers_enabled` + `printers` GPO in `gpo_engine.py`, Cockpit `plasma-gpo` (EN/ES), and `client/agent/printers.py` deploying driverless IPP Everywhere queues via `lpadmin` (`ipp://`/`ipps://`/`socket://`/`lpd://`, default printer support, idempotent fingerprint cache, zero-tattooing removal of only GPO-managed queues on unlink).
- ~~**User Profile Photos (`thumbnailPhoto` in AD):**~~ **Done** — Browser-side 256×256 JPEG (≤100 KB) square crop/upload in Cockpit `ad-directory` (stored in standard AD `thumbnailPhoto`), served via `GET /api/v1/users/<user>/photo` (`ETag` + `user_photo_sha256` in `/api/v1/gpo` for both `agent` and `extension:read`), and synced by `client/agent/avatar.py` to AccountsService (`/var/lib/AccountsService/{icons,users}/<user>`) + `~/.face.icon` across Plasma 6, GNOME, and GDM with zero-tattooing revert.

## P2 — Scale & Enterprise (v2.2)

- **Async Offline Folder Sync ("Roaming Light" for Unstable Wi-Fi / Laptops):** Optional async, compressed (`rsync`/delta over Kerberos GSSAPI SSH or dedicated sync endpoint) mode complementing live SMB3/NFSv4 Folder Redirection — keeps user work 100 % on local SSD (zero UI freezes on Wi-Fi dropouts), enforces `--max-size` / `--bwlimit` / exclusions, and handles safe first-login pull before push + conflict policy. Can also be packaged standalone via Logon Scripts / `examples/` for constrained Wi-Fi deployments without bloating Core v2.0.
- **Bootloader (GRUB) GPO (Machine scope):** Configurable `GRUB_TIMEOUT` (e.g. `0`/hidden for kiosks), text vs. `gfxterm`, and corporate background reusing the Cockpit wallpaper library (with hash-guarded `grub-mkconfig`).
- **Multi-DC High Availability (`dc02`):** Secondary Samba 4 AD DC installer module, SYSVOL replication, and Multi-DC failover probing in SDDM greeter (`healthUrls` array).
- **Samba `usershares` GPO:** Policy controlling whether desktop users are allowed to create local Samba `usershares` (e.g. from Dolphin).

## P3 — Future / Optional (v3.0+)

- **Selective Windows AD GPO Interop (SYSVOL):** Evaluate reading safe, portable Windows AD policies (e.g. drive/SMB mappings, browser policies, proxy, basic wallpaper/lock timeout) on Linux — with strict precedence: **`linux-ad-gpo` native policies always override Windows GPOs**.
- **Optional Roaming Profiles (Core GPO):** Full roaming profile mode (kept strictly optional with clear caveats about network dependency).
- **Optional Network Infrastructure Modules:** `BIND9_DLZ` DNS backend option, Kea DHCPv4 + DDNS, FreeRADIUS 802.1X, and local Pacman/Flatpak cache mirrors.
