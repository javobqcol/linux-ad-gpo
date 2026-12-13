# Review Queue — `linux-ad-gpo`

> Things the maintainer flagged (or found during live tests) that need a decision or a fix **before** being implemented.
> Rule: nothing here gets coded without agreement. Close an item by moving it to *Resolved* with the commit hash.

_Last updated: 2026-12-13_

## Open

### R-08 · Optional GPO Wizard Cockpit plugin (`gpo-wizard`) — **agreed (design locked)**
- **Architecture (2026-12-09):** Packaged as an **optional, self-contained Cockpit plugin** (`server/cockpit/gpo-wizard/`) inside `linux-ad-gpo` — zero extra daemon, port, or repo/schema drift. Power users can skip/remove it cleanly without affecting `plasma-gpo`; non-specialist admins enable it for guided creation of 100% standard GPOs and links via `:8760` `/api/v1/*`.
- **Audience:** the person "in charge of IT" in a small organization (school, office, NGO), not necessarily a specialist. Neutral language in core; `plasma-gpo` remains the pro/advanced editor.
- **Flow:** 1. Who (computers / people → auto scope) · 2. Which (AD tree filtered by scope + count) · 3. Plain-language statements, each with: Yes / Block / Don't care · 4. Human-readable summary + conflict warnings · 5. Name → **create + link in one step**.
- **Extension-injectable presets:** Optional neutral presets in core ("Shared computer", "Office computer", "Unrestricted"). Extensions (e.g. `labwatch`, library, kiosk) can inject domain-specific presets into `gpo-wizard` via an optional `wizard_presets` entry in their `/etc/linux-ad-gpo/extensions.d/<ext>.json` manifest (EN/ES labels, scope, standard core rule keys, optional suggested OU).
- **Not for end users / teachers:** teachers use the `labwatch` portal (live classroom actions), never GPOs.
- **Open UI details (before coding):** step-by-step vs single page; which risky options stay hidden behind "advanced".

### R-11 · Network Shares UX & Protocol Rethink (Cockpit `plasma-gpo` + `shares.py`)
- **UI cleanup:** Remove the two hardcoded quick buttons (`shared` and `software`) from the shares UI — they don't fit core neutrality or `labwatch`. Core GPOs should focus on *mounting* shares cleanly, not hardcoding server share presets.
- **Write-permission check:** Investigate why `//dc01.ad.ucosa.com/shared` mounted at `/run/linux-ad-gpo/shares/<user>/shared` is readable but rejects writes despite `read only = no` in `smb.conf` (likely POSIX ownership on `/srv/samba/shared` and/or `mount.cifs` `uid`/`gid` options).
- **Protocol direction (5-min design before coding):** Evaluate **Kerberized NFSv4 (`sec=krb5`)** as the recommended Linux-native share transport (zero `smb.conf` edits, reuses AD Kerberos) alongside SMB3 for existing/Windows shares, plus a GPO rule to allow/block local Samba `usershares`.
- **Decoupled Samba shares (`include = /etc/samba/shares.conf`):** For small orgs serving SMB from the DC, keep `smb.conf` untouched and manage confined `/srv/samba/shares/<name>` entries via `/etc/samba/shares.d/*.conf` → `/etc/samba/shares.conf` + `smbcontrol all reload-config` (clean backups and painless migration to a dedicated fileserver later).

### R-15 · Policies appearing to require a full reboot instead of logout/live apply
- **Observed:** Some policies appear to only take effect after a full machine reboot instead of live (≤30 s) or at most a user logout/login.
- **Expected behavior:** Audit every GPO rule so none require a full reboot (only future boot-level rules like GRUB should). Document clearly per rule: *live (≤30 s)* vs *next logout/login*.

### R-17 · GPO verification matrix & semi-automated test harness
- **Need:** Systematically verify every GPO rule one by one with clear expected behavior ("what to enable → what to expect").
- **Direction:** Build a lightweight verification script/checklist that auto-checks all deterministic client state (XDG layers, guards, browser JSON, Polkit, SDDM `theme.conf.user`, shares) so manual testing only covers pure visual checks (wallpaper, SDDM, hidden icons, silent KRunner).

### R-21 · Audit earlier features for fragile DE/version-specific hacks
- **Context:** The architectural rule *"prioritize official OS/DE contracts and standards; avoid fragile hacks tied to a specific Plasma version"* was formalized on 2026-12-12 (starting with the `7a58bee` batch). Earlier client/server code (Hitos 1–5 and 6.1) predates this explicit review filter.
- **Action (non-blocking, scheduled later):** Audit existing client agent modules (`kiosk.py`, `system_rules.py`, `browsers.py`, `shares.py`, `01-base-sddm.sh`, `02-gpo-agent.sh`) to identify any brittle DE-version-specific mutations or undocumented workarounds, document them, and decide whether to replace each with an official OS/DE/freedesktop contract or keep it with explicit justification.

### R-22 · Cockpit Client Deployer & Version Manager plugin (`client-deploy`, design pending)
- **Need:** A Cockpit plugin to onboard/deploy workstations over SSH, detect whether `linux-ad-gpo` is already installed and which `agent_version` it runs (cross-checking `/api/v1/inventory` and live SSH), and trigger `upgrade` when outdated.
- **Architectural guardrails (before coding):** Thin UI wrapper over existing `client/deploy.sh` (zero duplicated install logic) + never persist SSH/AD passwords on disk (ephemeral stdin/env or dedicated DC deploy SSH key only).

### Small UI Polish (parking lot — remind maintainer to batch when ≥5 items)
1. **Effective Result readable labels (`plasma-gpo`):** display localized human rule names from `i18n` alongside raw keys in the Effective Result table.
2. **Password visibility toggle ("eye" icon):** add show/hide password eye button on SDDM login / password-change inputs and Cockpit `ad-directory` password fields.
3. **Allowed Workstations picker/chips (`ad-directory`):** replace raw comma-separated workstation text entry with an instant AD computer search/typeahead + removable chips widget (same UX as `R-09` groups picker).
4. **Wallpaper preview thumbnail scaling (`plasma-gpo`):** reflect `Center` and `Tile` modes visually inside the small 192×108 preview box (currently `object-fit: none` crops centered images inside the thumbnail).
5. **Wallpaper background fill color for `Fit` / `Center` (`system_rules.py` + `kiosk.py`):** set a dark neutral background color (`Color=#0f172a` or `#000000` in Plasma `org.kde.image`, matching SDDM) instead of harsh white letterboxing when an image doesn't fill the screen (optionally configurable later).

## Resolved

- **R-01 / R-02 / R-03 / R-07 · Cockpit `plasma-gpo` UX pass (`8eec61c`, verified live 2026-12-13):** Empty-state-only *Starter GPOs* with confirmation, `Unlinked` / `N links` / `Incompatible` badges in GPO list, scope-aware assignment preselecting the open GPO with OU subtree object counts, honest links table flagging incompatible scopes in red and opposite-scope OUs in amber, and live **Effective Result** dry-run panel reusing `server.api.gpo_engine.evaluate_from_sysvol`.
- **R-04 · Zero-tattooing revert for wallpapers (`7a58bee`, verified live 2026-12-12):** SDDM (`sync_sddm_wallpaper`), lockscreen (reversible XDG `kscreenlockerrc` overlay + legacy tattoo cleanup), and desktop wallpaper (`revert_plasma_wallpaper`) all restore the pre-GPO default cleanly on Disabled, Not configured, or unlinked GPO.
- **R-05 · Hito 6.1 step 1c SDDM theme presets (`a7c2c57`, verified live 2026-12-13):** Verified `split`, `light`, `dark`, and clean revert to deploy default on `v2-arch` against `dc01.ad.qlman.internal`.
- **R-06 · Hito 6.1 step 1d SDDM video/GIF (dropped 2026-12-13):** Intentionally dropped to avoid SDDM-specific cosmetic QML debt ahead of `plasma-login-manager` / multi-DE (`GDM`). Replaced by portable wallpaper scaling (`R-10`) and DM abstraction in [BACKLOG.md](BACKLOG.md).
- **R-09 · Group picker/typeahead & chips in `ad-directory` (`5da0f3b`, verified live 2026-12-13):** Replaced raw comma-separated group text input in user create/edit with an instant AD group search combobox + removable chips (`Enter`/`Esc`/`Backspace`) and replaced batch `+Group`/`-Group` `window.prompt` with a real AD group dropdown modal.
- **R-10 · Portable image fit/scaling modes (`5da0f3b`, verified live 2026-12-13):** Added semantic `fill`/`fit`/`center`/`stretch`/`tile` modes across `gpo_engine.py` (with `DEPENDENT_GUARDS`), Cockpit `plasma-gpo`, SDDM `theme.conf.user` + `Main.qml` (`Image.fillMode`), lockscreen `kscreenlockerrc` (`FillMode[$i]`), and Plasma desktop wallpaper (`FillMode` apply + zero-tattooing revert). Verified live on `v2-arch` (SDDM + Plasma desktop).
- **R-12 · Silent KRunner suppression & live restore (`7a58bee`, verified live 2026-12-12):** 3-layer contract approach — KDE Kiosk (`action/run_command[$i]=false`), silent freedesktop `.desktop` (`Exec=/bin/true`, `DBusActivatable=false`), and locale-independent live D-Bus `org.kde.kglobalaccel` (`allShortcutInfos` + `setForeignShortcut`) working identically on Plasma 6 Wayland (`kwin_wayland`) and X11 across Enabled / Disabled / Not configured.
- **R-13 · RFC2307 UNIX attributes in `ad-directory` (`5f9f143`, verified live 2026-12-13):** Verified `--use-rfc2307` + `idmap_ldb:use rfc2307 = yes` and ensured `Domain Users` gets default `gidNumber=10000` in `01-samba-ad.sh`; added `uidNumber`, `gidNumber`, `unixHomeDirectory`, `loginShell` support + next-UID/GID auto-fill and validation for users and groups (`--nis-domain` + `--gid-number`) in `ad-directory`. Verified full create/update round-trip live on `dc01.ad.qlman.internal`.
- **R-14 · Hide Discover & System Settings from application menu (`7a58bee`, verified live 2026-12-12):** Fixed Contract v1 `XDG_DATA_DIRS` loader in `02-gpo-agent.sh` to append `${_dir}/share` and added `org.kde.systemsettings.desktop` + `KRUNNER_APPS` hidden overlays + `kbuildsycoca6` refresh. Maintainer decision: intentionally do not hack user-pinned panel launchers in `appletsrc` to avoid fragile DE-specific coupling.
- **R-16 · Desktop wallpaper apply under Kiosk lock (`7a58bee`, verified live 2026-12-12):** Snapshots original containments and writes `plasma-org.kde.plasma.desktop-appletsrc` + restarts `plasma-plasmashell.service` when desktop Kiosk locks are active, reverting cleanly when disabled/unset.
- **R-18 · Must change password at next logon (`8eec61c`, verified live 2026-12-13):** Cleared `UF_DONT_EXPIRE_PASSWD` (`0x10000`) in `ad-directory` when `must_change=true`, fixed Arch PAM `password` stack + explicit SSSD `auth_provider`/`chpass_provider = ad` (native PAM ready for GDM/TTY/SSH/future `plasma-login-manager`), added DM-agnostic TLS endpoints `POST /api/v1/password/{preflight,change}` (`server/api/password_service.py` via `kinit -S kadmin/changepw` + Samba `Net.change_password`), and added inline password-change view in SDDM `Main.qml` avoiding upstream `sddm/sddm #472/#716` hang.
- **R-19 · Login after moving user between OUs (`8eec61c`, verified live 2026-12-13):** Fixed `resolve_ou_rel()` in `ad-directory` to match real `OU=Users` before `CN=Users`, replaced free-text batch move prompt with real AD OU dropdown modal, and set official `entry_cache_user_timeout = 60` + `[pam] pam_id_timeout = 5` in `sssd.conf`.
- **R-20 · `block_usb_storage` Polkit enforcement (`7a58bee`, verified live 2026-12-12):** Made `/run/linux-ad-gpo` (`0755`) and `/run/linux-ad-gpo/state/<uid>.json` (`0644 root:root`) readable by `polkitd` and broadened `49-linux-ad-gpo-usb.rules` to cover `org.freedesktop.udisks2.filesystem-mount*` and `encrypted-unlock*`.
