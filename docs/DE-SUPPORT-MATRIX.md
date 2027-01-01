# Desktop Environment Support Matrix — `linux-ad-gpo`

> **Design rule ("Single Intent, Native Translation"):** Administrators configure **intent** once in Cockpit. The workstation agent translates each rule to the official contract of the detected desktop environment (KDE Plasma 6 / SDDM or GNOME / GDM). Core never duplicates rules per DE and never mixes SDDM into a pure GNOME workstation.

## 1. Common Layer (DE-Agnostic — KDE Plasma 6 & GNOME)

Works identically across Arch, Fedora, Debian/Kubuntu, and openSUSE regardless of desktop environment:

- **Identity & Access:** Samba 4 AD join, SSSD + Kerberos SSO, `userWorkstations`, `PAM_NEW_AUTHTOK_REQD` (native in GDM/TTY/SSH; TLS inline flow in SDDM), AD computer quarantine.
- **Privileged Access:** Machine GPO `sudo_groups` → `/etc/sudoers.d/50-linux-ad-gpo` (`0440`, validated with `visudo -cf`).
- **System & Power:** `disable_tty`, `disable_faillock`, `disable_bluetooth`, `disable_sleep` (`systemd` + DE power), `scheduled_shutdown`, NTP time sync (preserving workstation locale/timezone/keymap by default).
- **Software & Storage:** Declarative `flatpak_apps` (Flathub), Polkit `block_usb_storage`, SMB3 Kerberos SSO & Kerberized NFSv4 (`shared_resources`), `logon_scripts`, `clean_downloads_on_login`.
- **Managed Browsers:** Chrome, Chromium, Brave, Edge, Firefox, Firefox ESR, LibreWolf policies + automatic hiding of unmanaged GNOME Web (`org.gnome.Epiphany.desktop`) when browser restrictions are active.
- **App Hiding:** Freedesktop `.desktop` overlays via Contract v1 `XDG_DATA_DIRS` (including `/etc/systemd/user-environment-generators/90-linux-ad-gpo-xdg` for GNOME Wayland & Plasma 6): Terminal, Software Store (Discover / GNOME Software), System Settings.
- **Portable Visual & Session Intent (translated natively to both DEs):**
  - Desktop & lockscreen wallpapers + fit modes (`fill`/`fit`/`center`/`stretch` + `#0f172a` fill) with zero-tattooing revert.
  - Screen autolock & idle timeout, lock-screen disable, user-switching disable, command-line lockdown, reduced animations (`kwin_low_effects` → `enable-animations=false`).

## 2. KDE Plasma 6 Specific

- Granular Kiosk action restrictions (`unlockedDesktop`, `menuedit`, movable/editable toolbars), individual System Settings KCM locks (`kcm_*`), silent KRunner suppression (XDG + live `kglobalaccel` D-Bus), Baloo indexing disable, and SDDM greeter theme presets (`dark`/`light`/`split`) & login wallpaper.

## 3. GNOME / GDM Specific (Closed v2.x Scope)

- **GDM Display Manager:** Preserved 100 % on GNOME workstations without Plasma (never installs or forces SDDM); deploys official `/etc/dconf/db/gdm.d/00-linux-ad-gpo` with `disable-user-list=true` for AD login hygiene.
- **GNOME Shell Lockdown (`gnome_dconf.py`):** Native `/etc/dconf/db/gpo.d/` + mandatory `locks/` + `dconf update` (automatic no-op on pure KDE hosts), including `disable-user-extensions=true` when desktop lockdown is enabled.

## 4. Explicitly Out of Scope (v2.x Boundary)

- Replicating KDE-only KCM/toolbar controls inside GNOME (or dozens of obscure `dconf` keys with low operational value).
- Classroom extension `aulawatch` (screen monitoring, attention lock, `krfb` remote control) targets **KDE Plasma 6** only in v2.x; GNOME support in `aulawatch` is deferred to a separate future milestone if ever needed.
