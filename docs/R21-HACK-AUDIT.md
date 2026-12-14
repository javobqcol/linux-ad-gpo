# Client Standards & Fragile-Hack Audit (`R-21`)

> Audited on **2026-12-14** against Hard Rule #7 (*"Prioritize official Linux, Samba/AD, freedesktop, PAM, Polkit, and DE standards; avoid brittle workarounds tied to a specific Plasma or display-manager version"*).

## Scope Audited

`client/agent/kiosk.py`, `client/agent/system_rules.py`, `client/agent/browsers.py`, `client/agent/shares.py`, `client/agent/flatpak_worker.py`, `client/agent/sync.py`, `client/lib/00-ad-join.sh`, `client/lib/01-base-sddm.sh`, `client/lib/02-gpo-agent.sh`.

## 1. Issues Found & Fixed in `R-21`

| File | Finding | Resolution |
|---|---|---|
| `client/agent/system_rules.py` | Dead legacy `apply_lockscreen_wallpaper()` mutated user `~/.config/kscreenlockerrc` directly (superseded in R-04 by reversible XDG overlay). | **Removed** dead function so no code path can accidentally tattoo user config. |
| `client/agent/kiosk.py` | `kbuildsycoca6` invocation hardcoded `XDG_CONFIG_DIRS`/`XDG_DATA_DIRS` to core's `udir`, bypassing higher-priority Contract v1 extension layers in `/etc/linux-ad-gpo/xdg-layers.d/*.conf`. | Added `resolve_xdg_layer_dirs()` reading `/etc/linux-ad-gpo/xdg-layers.d/*.conf` dynamically in Contract v1 priority order. |
| `client/lib/02-gpo-agent.sh` | PAM session hook loop only covered `sddm` and `plasmalogin`, omitting `gdm-password`. | Added `gdm-password` (only injected when present) for future GNOME/GDM compatibility. |

*(Previously fixed before this audit: Plasma 6.6 dropped `Image.Tile` → removed in `955ba73`; `disable_tty`, `disable_sleep`, `kwin_low_effects`, `disable_baloo` live apply & revert → fixed in `95435b2`; SMB3 ccache/ACL & Kerberized NFSv4 → fixed in `0bf8a09`.)*

## 2. Verified Official Contracts (Clean — No Action Needed)

- **KDE Kiosk & ScreenLocker (`kiosk.py`):** Per-key `[$i]` XDG overlays (`kdeglobals`, `kscreenlockerrc`), `org.kde.screensaver configure` D-Bus, freedesktop `.desktop` hiding (`Hidden=true`, `NoDisplay=true`), locale-independent `org.kde.kglobalaccel` D-Bus (`allShortcutInfos` + `setForeignShortcut`).
- **Execution Guards & Polkit (`02-gpo-agent.sh`, `kiosk.py`):** Standard `/usr/local/bin` PATH wrappers isolated by Contract v1 `*.core` suffix; standard Polkit JS rule (`49-linux-ad-gpo-usb.rules`) reading `/run/linux-ad-gpo/state/<uid>.json`.
- **Managed Browsers (`browsers.py`):** Official enterprise JSON policy dirs for Chrome, Chromium, Brave, Edge, Firefox, Firefox ESR, and LibreWolf + Contract v1 `firefox-policies.d/*.json` merger.
- **AD Join & Auth (`00-ad-join.sh`):** Official `net ads join`, SSSD `id/auth/chpass_provider = ad`, `dyndns_update = True`, `ad_access_filter`, and distro-native PAM tools (`authselect`, `pam-auth-update`, `pam-config`, Arch `system-auth`).
- **Network Shares & Flatpak (`shares.py`, `flatpak_worker.py`):** Standard kernel `mount -t cifs` (SMB3 Kerberos SSO) and `mount -t nfs4` (`sec=krb5|krb5i|krb5p|sys`), plus official `flatpak --system` CLI.

## 3. Documented Pragmatic Trade-Offs (Kept with Explicit Justification)

1. **`update_appletsrc_wallpaper` + `plasma-plasmashell.service` restart (`system_rules.py`, R-16):**
   - *Reason:* Plasma intentionally rejects D-Bus `org.kde.PlasmaShell.evaluateScript` when Kiosk desktop locks (`unlockedDesktop=false`) are active.
   - *Guardrail:* Only used when `kiosk_locked=True` or `evaluateScript` fails; always snapshots original per-containment `Image`, `FillMode`, and `Color` to `desktop-wp-orig-<uid>.json` for zero-tattooing revert.
2. **SDDM inline password change via `/api/v1/password/{preflight,change}` (`01-base-sddm.sh`, R-18):**
   - *Reason:* Upstream SDDM (`sddm/sddm #472/#716`) hangs on PAM `PAM_NEW_AUTHTOK_REQD`.
   - *Guardrail:* Native SSSD/PAM `chpass_provider = ad` remains configured in `00-ad-join.sh` for GDM, TTY, SSH, and future `plasma-login-manager`.
3. **KWallet disable (`/etc/xdg/kwalletrc`) & `/etc/chromium-flags.conf` (`01-base-sddm.sh`):**
   - *Reason:* Eliminates stale local keyring unlock prompts on roaming AD domain accounts. Uses standard system XDG/Chromium drop-in files without mutating binaries or user homes.
4. **SDDM QML theme (`01-base-sddm.sh`):**
   - *Reason:* SDDM-specific by nature; future DM abstraction (`plasma-login-manager`, GDM) is tracked in [BACKLOG.md](BACKLOG.md).
