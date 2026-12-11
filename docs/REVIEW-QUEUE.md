# Review Queue — `linux-ad-gpo`

> Things the maintainer flagged (or found during live tests) that need a decision or a fix **before** being implemented.
> Rule: nothing here gets coded without agreement. Close an item by moving it to *Resolved* with the commit hash.

_Last updated: 2026-12-09_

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

### R-04 · Reverting when a GPO stops applying (agent) — **agreed (ready to implement)**
- **Observed (code):** When a GPO is unlinked or its rule is left "Not configured", the SDDM and lockscreen wallpapers stay in place (tattooing). Only an explicit **Disabled** restores the default. The SDDM theme style (1c), by contrast, does revert.
- **Agreed decision (2026-12-09):** Zero tattooing on agent-managed visual/system rules. Whenever no active GPO sets a value (effective "Not configured" or GPO unlinked), the agent always restores the deploy default, matching 1c.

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

### R-12 · Suppress misleading "failed" notifications for policy-disabled tools (e.g. KRunner)
- **Observed:** With `krunner` disabled by GPO, pressing `Alt+Space` shows a Plasma notification claiming *"KRunner failed"*, which is misleading — it was intentionally blocked by policy.
- **Expected behavior:** Policy-disabled shortcuts/tools (like KRunner) must fail silently / not trigger at all (e.g. disabling the global shortcut / `run_command=false` in KDE restrictions and suppressing error popups for blocked guards), so users see nothing instead of a fake crash.

### R-13 · RFC2307 UNIX attributes (`uidNumber`, `gidNumber`, `loginShell`, `unixHomeDirectory`) in `ad-directory`
- **Observed:** Samba AD is provisioned with RFC2307 support (`--use-rfc2307` / `idmap_ldb:use rfc2307 = yes`), but creating/editing users and groups in Cockpit `ad-directory` does not yet expose or auto-assign RFC2307 UNIX attributes.
- **Direction:** Verify `--use-rfc2307` in `01-samba-ad.sh` and support optional/auto-assigned RFC2307 UNIX attributes (`uidNumber`, `gidNumber`, `unixHomeDirectory`, `loginShell`) when creating/editing AD users and groups (essential for enterprise Linux/NFSv4 UID consistency), alongside the group picker (`R-09`) and user avatar (`thumbnailPhoto`, P1 backlog).

### R-14 · Hide Discover & System Settings icons when disabled by GPO
- **Observed:** When Discover or System Settings are blocked by policy, the execution block works, but their icons still show up in the menu/panel.
- **Expected behavior:** Policy-disabled apps (Discover, System Settings, etc.) should also disappear from the launcher/menu (`Hidden=true` `.desktop` overrides + `kbuildsycoca6` refresh, and clean up pinned launchers where feasible).

### R-15 · Policies appearing to require a full reboot instead of logout/live apply
- **Observed:** Some policies appear to only take effect after a full machine reboot instead of live (≤30 s) or at most a user logout/login.
- **Expected behavior:** Audit every GPO rule so none require a full reboot (only future boot-level rules like GRUB should). Document clearly per rule: *live (≤30 s)* vs *next logout/login*.

### R-16 · Desktop wallpaper blocked by our own Kiosk lock — **root cause found**
- **Observed (2026-12-11):** With Kiosk policies disabled, `desktop_wallpaper` applies cleanly (even on Debian). With all Kiosk policies enabled (`kiosk_unlocked_desktop`, `kiosk_config_desktop`, `kiosk_configure_locked`), wallpaper changes stop applying.
- **Root cause:** The agent enables Plasma Kiosk locks first, and then tries to change the wallpaper via `plasmashell` (`evaluateScript`) as the locked user — so Plasma's own Kiosk lock refuses the wallpaper write.
- **Fix direction:** Apply/update the wallpaper configuration before enforcing the Kiosk lock (or write the managed wallpaper directly into the XDG overlay / `plasma-org.kde.plasma.desktop-appletsrc` outside the locked `evaluateScript` path). Also verified API security: remote requests without `X-API-Token` properly return `{"ok": false, "error": "unauthorized"}` (only loopback `127.0.0.1` bypasses).

### R-17 · GPO verification matrix & semi-automated test harness
- **Need:** Systematically verify every GPO rule one by one with clear expected behavior ("what to enable → what to expect").
- **Direction:** Build a lightweight verification script/checklist that auto-checks all deterministic client state (XDG layers, guards, browser JSON, Polkit, SDDM `theme.conf.user`, shares) so manual testing only covers pure visual checks (wallpaper, SDDM, hidden icons, silent KRunner).

### R-18 · "Must change password at next logon" does not prompt on login
- **Observed:** Changing a user's password in `ad-directory` and checking *"require password change at next logon"* has no visible effect when logging into the client.
- **Suspects to inspect:** (1) verify `ad-directory` sets `pwdLastSet=0` / `--must-change-at-next-login` properly in AD; (2) check whether our custom Qt6 QML SDDM theme (`01-base-sddm.sh`) handles PAM `chauthtok` / expired-password change prompts; (3) verify SSSD/PAM account+password stack.

### R-19 · User could not log in after moving between OUs (`operation-users` → `Users`)
- **Observed:** Moving a user from `OU=operation-users` to `OU=Users` prevented them from logging in afterwards.
- **Suspects to inspect:** Check `ad-directory` move operation (did it alter `userAccountControl` or DN attributes?), SSSD `ad_access_filter` / `ldap_user_search_base` / stale cache, and whether `OU=Users` vs `CN=Users` caused a mismatch.

### R-20 · `block_usb_storage` does not block removable USB mounting (Polkit)
- **Observed (2026-12-11):** With a real removable USB drive on `WKST-DEBIAN`, `m.smith` can mount USB drives both when `block_usb_storage` is enabled and when it is disabled.
- **Suspects to inspect:** Check key name (`block_usb_storage` vs what `kiosk.py` writes to `/run/linux-ad-gpo/state/<uid>.json`), `linux-ad-gpo-check-usb` exit code/permissions (Polkit runs as `polkitd`), and `49-linux-ad-gpo-usb.rules` execution on Debian 13.

## Resolved
_(empty)_
