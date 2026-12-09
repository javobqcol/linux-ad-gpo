# Future Ideas & Evaluation Backlog — `linux-ad-gpo`

> Parking lot for useful ideas raised during testing so core milestones stay focused. Items here are evaluated and prioritized for v2.1 / Milestone 6+.

- **User Profile Photos (`thumbnailPhoto` in AD):** Upload/crop user avatar photos in Cockpit `ad-directory` (stored in standard AD `thumbnailPhoto` attribute) and sync automatically to `~/.face.icon` / AccountsService so they appear in KDE Plasma 6, SDDM login, and extension portals.
- **Multi-DC High Availability (`dc02`):** Secondary Samba 4 AD DC installer module, SYSVOL replication, and Multi-DC failover probing in SDDM greeter (`healthUrls` array).
- **Bootloader (GRUB) GPO (Machine scope):** Configurable `GRUB_TIMEOUT` (e.g., `0`/hidden for labs/kiosks), text vs. `gfxterm`, and corporate background reusing the Cockpit wallpaper library (with hash-guarded `grub-mkconfig` regeneration).
- **SDDM Theme Preset GPO:** Expose `sddm_theme_style` (`dark` | `light` | `split`) directly in Cockpit `plasma-gpo` to switch the SDDM greeter layout fleet-wide.
- **GNOME Desktop Backend (`v2.1`):** Optional `client/agent/gnome_dconf.py` translating the existing desktop-agnostic GPO rules into per-user reversible `dconf` profiles + locks.
- **Optional Network Infrastructure Modules:** `BIND9_DLZ` DNS backend option, Kea DHCPv4 + DDNS, FreeRADIUS 802.1X, and local Pacman/Flatpak cache mirrors.
- **Printers (CUPS) GPO & Simple Native Quotas:** Machine-scope `printers` GPO deploying driverless IPP Everywhere queues via `lpadmin` (decoupled by URI — works whether CUPS runs on the DC, a dedicated print server, or a container, with zero tattooing on unlink) + optional central CUPS queue management using native `job-page-limit` / `job-quota-period` and AD group ACLs (`-u allow:@group`). Extensions like `labwatch` can pause/resume classroom printing via hooks.
