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

### R-04 · Reverting when a GPO stops applying (agent)
- **Observed (code):** When a GPO is unlinked or its rule is left "Not configured", the SDDM and lockscreen wallpapers stay in place (tattooing). Only an explicit **Disabled** restores the default. The SDDM theme style (1c), by contrast, does revert.
- **Decision needed:** Consistent behavior across visual rules. Proposal: "not configured" = restore the deploy default, as 1c does.

### R-05 · Hito 6.1 step 1c — live test pending
- Commit `a7c2c57`, server deployed. Test plan in the chat / PROJECT-STATUS. Run it after linking the GPO (R-03).

### R-06 · Hito 6.1 step 1d — pending (do not start until R-05 is OK)
- Optional GIF/video SDDM background with `SDDM_VIDEO=yes` in `client.conf` and a safe fallback to a still image.

### R-07 · Cockpit UX pass (umbrella for R-01 + R-02 + R-03 lesson)
- A single, agreed redesign of the `plasma-gpo` flow: create GPO → assign it → see the effective result. Discuss on paper first, code later.

### R-08 · GPO Wizard for non-specialist admins (core, neutral)
- **Audience:** the person "in charge of IT" in a small organization (school, office, NGO), not necessarily a specialist. It lives in the **core** with neutral language; the classic editor stays as "advanced mode".
- **Flow:** 1. Who (computers / people → auto scope) · 2. Which (AD tree filtered by scope + count) · 3. Plain-language statements, each with: Yes / Block / Don't care · 4. Human-readable summary + conflict warnings · 5. Name → **create + link in one step**.
- **Presets:** optional, neutral in the core ("Shared computer", "Office computer", "Unrestricted"). Domain-specific presets (e.g. classroom) are contributed by extensions via the contract (to design: e.g. `extensions.d/` preset JSON).
- **Not for end users / teachers:** teachers use the `labwatch` portal (live classroom actions), never GPOs.
- Open questions: step-by-step vs single page; hiding risky options behind "advanced".

## Resolved
_(empty)_
