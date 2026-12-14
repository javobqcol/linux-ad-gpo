# GPO Apply Timing & Revert Matrix (`R-15`)

> **Rule:** Zero current `linux-ad-gpo` policies require a full machine reboot. Every rule takes effect either **live (≤ 30 s)** on the next sync cycle or on the **next user logout/login** (only future boot-level rules such as GRUB will require a reboot).

## Machine Scope

| Rule Key(s) | Apply Timing | Live Mechanism / Contract | Clean Revert (`Disabled` / `Not configured`) |
|---|---|---|---|
| `disable_tty` | **Live (≤ 30 s)** | Writes `99-linux-ad-gpo-tty.conf` (`NAutoVTs=0`) + `systemctl mask --now autovt@.service getty@tty2..6.service` | Removes drop-in + `systemctl unmask` |
| `disable_sleep`, `screen_off_minutes` | **Live (≤ 30 s)** | Masks `sleep/suspend/hibernate/hybrid-sleep.target` + writes `powerdevilrc` + `systemctl --user try-restart plasma-powerdevil.service` | Unmasks targets + removes managed `powerdevilrc` + restarts PowerDevil |
| `disable_baloo` | **Live (≤ 30 s)** | Writes `/etc/xdg/baloofilerc` + runs `balooctl6 disable` for active session | Removes managed `baloofilerc` + runs `balooctl6 enable` |
| `kwin_low_effects` | **Live (≤ 30 s)** | Writes `/etc/xdg/kwinrc` + D-Bus `org.kde.KWin /KWin reconfigure` | Removes managed `/etc/xdg/kwinrc` + D-Bus `reconfigure` |
| `disable_faillock`, `faillock_deny`, `faillock_unlock_time` | **Live (≤ 30 s)** | Writes `/etc/security/faillock.conf` + `faillock --reset` (next auth attempt) | Updates `/etc/security/faillock.conf` immediately |
| `disable_bluetooth` | **Live (≤ 30 s)** | `rfkill block bluetooth` + `systemctl mask --now bluetooth.service` | `unmask` + `rfkill unblock` + `enable --now` |
| `scheduled_shutdown`, `scheduled_shutdown_time` | **Live (≤ 30 s)** | Installs & starts `linux-ad-gpo-poweroff.timer` | Disables & removes service/timer |
| `flatpak_enabled`, `flatpak_apps`, `flatpak_remote_*` | **Live (async worker)** | Triggers `linux-ad-gpo-flatpak.service` when desired hash changes | Honors per-app `absent` / `unset` states |
| `sddm_theme_style`, `sddm_login_wallpaper`, `sddm_login_wallpaper_fit` | **Live at greeter** / **Next logout** | Writes `theme.conf.user` + `sddm-login.jpg`; runs `try-restart sddm.service` only if no user is logged in | Removes `theme.conf.user` & restores default/gradient (R-04) |

## User Scope

| Rule Key(s) | Apply Timing | Live Mechanism / Contract | Clean Revert (`Disabled` / `Not configured`) |
|---|---|---|---|
| `desktop_wallpaper`, `desktop_wallpaper_fit` | **Live (≤ 30 s)** | Plasma D-Bus `evaluateScript` (or Kiosk-safe `appletsrc` + `plasma-plasmashell.service` restart) with dark `#0f172a` fill | Restores pre-GPO `Image`, `FillMode`, `Color` snapshot (R-04) |
| `lockscreen_wallpaper`, `lockscreen_wallpaper_fit`, `screen_lock_autolock`, `screen_lock_timeout_minutes` | **Live (≤ 30 s)** | Reversible XDG `kscreenlockerrc` overlay + D-Bus `org.kde.screensaver configure` | Removes XDG `kscreenlockerrc` overlay + reconfigures |
| `kiosk_run_command` | **Live (≤ 30 s)** | KDE Kiosk + silent `.desktop` + live D-Bus `org.kde.kglobalaccel setForeignShortcut` (Wayland & X11, R-12) | Restores saved/default shortcuts via D-Bus + removes overlays |
| `block_terminal_apps`, `disable_discover`, `block_systemsettings` | **Live (≤ 30 s)** | Contract v1 `*.core` execution guards + hidden `.desktop` overlays + `kbuildsycoca6 --noincremental` | Removes `*.core` guards (preserving extension guards) + refreshes menu |
| `kcm_*` (`networkmanagement`, `kscreen`, `powerdevil`, `users`, `autostart`) | **Live (next app launch)** | `[KDE Control Module Restrictions]` in XDG `kdeglobals` | Removes key from XDG `kdeglobals` |
| `kiosk_unlocked_desktop`, `kiosk_configure_locked`, `kiosk_config_desktop`, `kiosk_menuedit`, `kiosk_movable_toolbars`, `kiosk_editable_toolbars`, `kiosk_shell_access`, `kiosk_lock_screen`, `kiosk_user_switching`, `kiosk_start_new_session` | **Next logout / login** | `[KDE Action Restrictions]` in XDG `kdeglobals` loaded by Plasma 6 via `/etc/xdg/plasma-workspace/env/linux-ad-gpo-xdg.sh` (PAM hook refreshes before Plasma starts) | Removes keys/file from XDG `kdeglobals`; active on next login |
| `block_usb_storage` | **Live (≤ 30 s)** | Polkit `49-linux-ad-gpo-usb.rules` reading `/run/linux-ad-gpo/state/<uid>.json` (R-20) | Flips `block_usb_storage: false` in state JSON |
| `shared_resources` (SMB3 / Kerberized NFSv4) | **Live (≤ 30 s)** | Mounts/unmounts into `/run/linux-ad-gpo/shares/<user>/` + symlinks under `~/Shares/` (R-11) | Lazy-unmounts & removes managed symlinks |
| Browser policies (`block_incognito`, `block_devtools`, `block_add_person`, `safe_search`, `disable_doh`, `block_extensions`, `browser_url_blocklist`, `browser_homepage`) | **Live (Chromium family)** / **Next browser restart (Firefox/LibreWolf)** | Writes `10-linux-ad-gpo.json` + merges `firefox-policies.d/*.json` (Contract v1) | Writes empty core policy + re-merges preserving extensions |
| `clean_downloads_on_login` | **Next login** | PAM `open_session` (`linux-ad-gpo-sync --pam`) | No-op on next login |
| `logon_scripts_enabled`, `logon_scripts` | **Next login** | Materializes scripts under `xdg/<user>/logon-scripts/` executed by `/etc/xdg/autostart/linux-ad-gpo-logon.desktop` | Removes disabled/unset scripts |
