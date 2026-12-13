# Review Queue — `linux-ad-gpo`

> Things the maintainer flagged (or found during live tests) that need a decision or a fix **before** being implemented.
> Rule: nothing here gets coded without agreement. Close an item by moving it to *Resolved* with the commit hash.

_Last updated: 2026-12-12_

## Open

### R-01 · "Load starter GPOs" button is intrusive (Cockpit `plasma-gpo`)
- **Observed:** The button sits next to the real GPOs and can be pressed by accident. It recreates GPOs `01`/`02`/`03` even if the admin deleted them on purpose. It doesn't overwrite a file with the same id, but it pollutes a domain that is already configured.
- **Maintainer view:** The core must help without getting in the way. Starter templates feel like classroom/extension material.
- **Proposal (to agree):**
  1. Show the button **only when there are no GPOs at all** (empty state), never when GPOs already exist.
  2. Always ask for confirmation and list the GPOs it will create.
  3. Evaluate moving the templates to `examples/` (CLI/JSON importable). Extensions such as `labwatch` would ship their own, through the contract, and only when the domain is empty.

### R-02 · GPO links: silent scope/target mismatch (Cockpit `plasma-gpo`)
- **Observed:** A **Machine** GPO linked to a user, or to a users-only OU/group, is saved and shows as "Active", but the engine (`_match_link`) never applies it. The same happens with a **User** GPO linked to a computer. There is no warning.
- **Also confusing:**
  - The "Link GPO" dropdown is not tied to the GPO open in the editor.
  - The title "Active Links (Computer: Root OU -> Leaf OU -> Group -> Computer; then User)" describes **precedence**, not assignment.
- **Proposal:**
  - Preselect the GPO open in the editor.
  - Filter targets by scope.
  - Flag incompatible links in red in the table.
  - Rename the title to "Assignment (who it applies to)" and move precedence to a note.
  - Optional: an "Effective result for host/user" button (dry-run of `/api/v1/gpo`).

### R-03 · WKST-DEBIAN does not show the GPO SDDM wallpaper — **diagnosed**
- **Cause (DC, 2026-12-09):** `linux-gpo/links.json` = `[]`. The GPOs exist (`01-workstation-baseline` with the SDDM wallpaper, `usuarios-normalitos`), but **none is linked**. `/api/v1/gpo?host=WKST-DEBIAN` returns `rules: {}`. It is not an agent bug.
- **Secondary factor:** WKST-DEBIAN had `sysadmin` logged in. The agent only restarts SDDM when nobody has a session open, so the change shows at the next logout.
- **Action:** Link the Machine GPO to `OU=Workstations` (or to the computer `WKST-DEBIAN`), log out, and wait ≤30 s.
- **Lesson:** Feeds R-02. The UI should make "GPO not linked" obvious, e.g. a "not linked" badge in the GPO list.

### R-05 · Hito 6.1 step 1c — live test pending
- Commit `a7c2c57`, server deployed. Test plan in the chat / PROJECT-STATUS. Run it after linking the GPO (R-03).

### R-06 · Hito 6.1 step 1d — pending (do not start until R-05 is OK)
- Optional GIF/video SDDM background with `SDDM_VIDEO=yes` in `client.conf` and a safe fallback to a still image.

### R-07 · Cockpit UX pass (umbrella for R-01 + R-02 + R-03 lesson) — **agreed (ready to implement)**
- Keep `plasma-gpo` clean and technical (the pro/advanced editor), but honest — 5 surgical changes without touching the engine:
  1. **Starter GPOs (R-01):** show only in the empty state (`0` GPOs) with a confirmation listing what will be created. Once `gpo-wizard` exists, presets live there.
  2. **Link visibility badge (R-03):** show `Unlinked` (amber) or `N links` (green) per GPO in the left list.
  3. **Scope-aware assignment (R-02):** preselect the open GPO in the link form and filter valid targets by scope (Machine vs User).
  4. **Honest links table (R-02):** rename title to *"Assignment (who it applies to)"* (move precedence to a small note) and flag any existing incompatible link in red with a warning.
  5. **Effective result button (R-02):** pick host (+ optional user), query `/api/v1/gpo`, and display the winning rules.

### R-08 · Optional GPO Wizard Cockpit plugin (`gpo-wizard`) — **agreed (design locked)**
- **Architecture (2026-12-09):** Packaged as an **optional, self-contained Cockpit plugin** (`server/cockpit/gpo-wizard/`) inside `linux-ad-gpo` — zero extra daemon, port, or repo/schema drift. Power users can skip/remove it cleanly without affecting `plasma-gpo`; non-specialist admins enable it for guided creation of 100% standard GPOs and links via `:8760` `/api/v1/*`.
- **Audience:** the person "in charge of IT" in a small organization (school, office, NGO), not necessarily a specialist. Neutral language in core; `plasma-gpo` remains the pro/advanced editor.
- **Flow:** 1. Who (computers / people → auto scope) · 2. Which (AD tree filtered by scope + count) · 3. Plain-language statements, each with: Yes / Block / Don't care · 4. Human-readable summary + conflict warnings · 5. Name → **create + link in one step**.
- **Extension-injectable presets:** Optional neutral presets in core ("Shared computer", "Office computer", "Unrestricted"). Extensions (e.g. `labwatch`, library, kiosk) can inject domain-specific presets into `gpo-wizard` via an optional `wizard_presets` entry in their `/etc/linux-ad-gpo/extensions.d/<ext>.json` manifest (EN/ES labels, scope, standard core rule keys, optional suggested OU).
- **Not for end users / teachers:** teachers use the `labwatch` portal (live classroom actions), never GPOs.
- **Open UI details (before coding):** step-by-step vs single page; which risky options stay hidden behind "advanced".

### R-09 · Group picker/typeahead in `ad-directory` user create/edit
- **Observed:** Assigning a group to a user currently requires typing/knowing the exact group name.
- **Agreed direction (2026-12-09):** Replace raw text entry with an instant search/typeahead combobox + removable chips backed by the real AD group list (scales cleanly from 5 to 5,000 groups, prevents typos). Optional enterprise follow-up: "Clone groups from existing user".

### R-10 · Image fit/scaling modes for SDDM, desktop wallpaper, and lockscreen
- **Need:** Alongside full revert-to-original on disable/unset (`R-04`), expose image scaling mode (*Fill*, *Fit*, *Center*, *Stretch*, *Tile*) consistently across SDDM, Plasma desktop wallpaper, and lockscreen.

### R-11 · Network Shares UX & Protocol Rethink (Cockpit `plasma-gpo` + `shares.py`)
- **UI cleanup:** Remove the two hardcoded quick buttons (`shared` and `software`) from the shares UI — they don't fit core neutrality or `labwatch`. Core GPOs should focus on *mounting* shares cleanly, not hardcoding server share presets.
- **Write-permission check:** Investigate why `//dc01.ad.ucosa.com/shared` mounted at `/run/linux-ad-gpo/shares/<user>/shared` is readable but rejects writes despite `read only = no` in `smb.conf` (likely POSIX ownership on `/srv/samba/shared` and/or `mount.cifs` `uid`/`gid` options).
- **Protocol direction (5-min design before coding):** Evaluate **Kerberized NFSv4 (`sec=krb5`)** as the recommended Linux-native share transport (zero `smb.conf` edits, reuses AD Kerberos) alongside SMB3 for existing/Windows shares, plus a GPO rule to allow/block local Samba `usershares`.
- **Decoupled Samba shares (`include = /etc/samba/shares.conf`):** For small orgs serving SMB from the DC, keep `smb.conf` untouched and manage confined `/srv/samba/shares/<name>` entries via `/etc/samba/shares.d/*.conf` → `/etc/samba/shares.conf` + `smbcontrol all reload-config` (clean backups and painless migration to a dedicated fileserver later).

### R-13 · RFC2307 UNIX attributes (`uidNumber`, `gidNumber`, `loginShell`, `unixHomeDirectory`) in `ad-directory`
- **Observed:** Samba AD is provisioned with RFC2307 support (`--use-rfc2307` / `idmap_ldb:use rfc2307 = yes`), but creating/editing users and groups in Cockpit `ad-directory` does not yet expose or auto-assign RFC2307 UNIX attributes.
- **Direction:** Verify `--use-rfc2307` in `01-samba-ad.sh` and support optional/auto-assigned RFC2307 UNIX attributes (`uidNumber`, `gidNumber`, `unixHomeDirectory`, `loginShell`) when creating/editing AD users and groups (essential for enterprise Linux/NFSv4 UID consistency), alongside the group picker (`R-09`) and user avatar (`thumbnailPhoto`, P1 backlog).

### R-15 · Policies appearing to require a full reboot instead of logout/live apply
- **Observed:** Some policies appear to only take effect after a full machine reboot instead of live (≤30 s) or at most a user logout/login.
- **Expected behavior:** Audit every GPO rule so none require a full reboot (only future boot-level rules like GRUB should). Document clearly per rule: *live (≤30 s)* vs *next logout/login*.

### R-17 · GPO verification matrix & semi-automated test harness
- **Need:** Systematically verify every GPO rule one by one with clear expected behavior ("what to enable → what to expect").
- **Direction:** Build a lightweight verification script/checklist that auto-checks all deterministic client state (XDG layers, guards, browser JSON, Polkit, SDDM `theme.conf.user`, shares) so manual testing only covers pure visual checks (wallpaper, SDDM, hidden icons, silent KRunner).

### R-18 · "Must change password at next logon" does not prompt on login
- **Observed:** Changing a user's password in `ad-directory` and checking *"require password change at next logon"* has no visible effect when logging into the client.
- **Suspects to inspect:** (1) verify `ad-directory` sets `pwdLastSet=0` / `--must-change-at-next-login` properly in AD; (2) check whether our custom Qt6 QML SDDM theme (`01-base-sddm.sh`) handles PAM `chauthtok` / expired-password change prompts; (3) verify SSSD/PAM account+password stack.

### R-19 · User could not log in after moving between OUs (`operation-users` → `Users`)
- **Observed:** Moving a user from `OU=operation-users` to `OU=Users` prevented them from logging in afterwards.
- **Suspects to inspect:** Check `ad-directory` move operation (did it alter `userAccountControl` or DN attributes?), SSSD `ad_access_filter` / `ldap_user_search_base` / stale cache, and whether `OU=Users` vs `CN=Users` caused a mismatch.

## Resolved

- **R-04 · Zero-tattooing revert for wallpapers (`7a58bee`, verified live 2026-12-12):** SDDM (`sync_sddm_wallpaper`), lockscreen (reversible XDG `kscreenlockerrc` overlay + legacy tattoo cleanup), and desktop wallpaper (`revert_plasma_wallpaper`) all restore the pre-GPO default cleanly on Disabled, Not configured, or unlinked GPO.
- **R-12 · Silent KRunner suppression & live restore (`7a58bee`, verified live 2026-12-12):** 3-layer contract approach — KDE Kiosk (`action/run_command[$i]=false`), silent freedesktop `.desktop` (`Exec=/bin/true`, `DBusActivatable=false`), and locale-independent live D-Bus `org.kde.kglobalaccel` (`allShortcutInfos` + `setForeignShortcut`) working identically on Plasma 6 Wayland (`kwin_wayland`) and X11 across Enabled / Disabled / Not configured.
- **R-14 · Hide Discover & System Settings from application menu (`7a58bee`, verified live 2026-12-12):** Fixed Contract v1 `XDG_DATA_DIRS` loader in `02-gpo-agent.sh` to append `${_dir}/share` and added `org.kde.systemsettings.desktop` + `KRUNNER_APPS` hidden overlays + `kbuildsycoca6` refresh. Maintainer decision: intentionally do not hack user-pinned panel launchers in `appletsrc` to avoid fragile DE-specific coupling.
- **R-16 · Desktop wallpaper apply under Kiosk lock (`7a58bee`, verified live 2026-12-12):** Snapshots original containments and writes `plasma-org.kde.plasma.desktop-appletsrc` + restarts `plasma-plasmashell.service` when desktop Kiosk locks are active, reverting cleanly when disabled/unset.
- **R-20 · `block_usb_storage` Polkit enforcement (`7a58bee`, verified live 2026-12-12):** Made `/run/linux-ad-gpo` (`0755`) and `/run/linux-ad-gpo/state/<uid>.json` (`0644 root:root`) readable by `polkitd` and broadened `49-linux-ad-gpo-usb.rules` to cover `org.freedesktop.udisks2.filesystem-mount*` and `encrypted-unlock*`.
