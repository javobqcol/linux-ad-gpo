#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Semi-automated client GPO verification harness (R-17).

Inspects deterministic on-disk/runtime state on a linux-ad-gpo workstation against the
resolved effective GPO JSON (fetched live from Core API or provided via --gpo-json),
reporting PASS/FAIL per rule and printing only the minimal manual visual checklist.

Usage:
  sudo python3 tools/verify-gpo.py [--user <ad-user>] [--json]
  python3 tools/verify-gpo.py --gpo-json /path/to/gpo.json --user alice --etc /tmp/etc ...
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
for _cand in (str(REPO_ROOT / "client"), "/usr/local/lib/linux-ad-gpo"):
    if os.path.isdir(os.path.join(_cand, "agent")) and _cand not in sys.path:
        sys.path.insert(0, _cand)

from agent.api_client import CoreApiClient  # noqa: E402
from agent.config import AgentConfig  # noqa: E402
from agent.kiosk import ACTION_MAP, KCM_MAP  # noqa: E402
from agent.shares import normalize_nfs_sec, read_proc_mounts  # noqa: E402
from agent.sync import detect_active_session  # noqa: E402
from agent.system_rules import (  # noqa: E402
    DEFAULT_WALLPAPER_BG_COLOR,
    SUDOERS_DROPIN_NAME,
    format_sudoers_group,
    normalize_wallpaper_fit,
    resolve_plasma_fill_mode,
)


@dataclass
class CheckResult:
    rule: str
    status: str  # "PASS" | "FAIL" | "MANUAL"
    detail: str


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def verify_effective_rules(
    rules: dict[str, Any],
    *,
    config: AgentConfig,
    username: str = "",
    uid: int = 0,
    uhome: str = "",
    etc_dir: str | Path = "/etc",
    mounts: dict[str, dict[str, Any]] | None = None,
) -> list[CheckResult]:
    """Verify deterministic workstation state against resolved effective GPO rules."""
    results: list[CheckResult] = []
    etc = Path(etc_dir)
    bg_dir = Path(config.backgrounds_dir)
    sddm_dir = Path(config.sddm_theme_dir)
    xdg_user = config.xdg_base / username if username else None
    guards_user = config.guards_base / username if username else None

    def add(rule: str, ok: bool, detail_ok: str, detail_fail: str) -> None:
        results.append(CheckResult(rule=rule, status="PASS" if ok else "FAIL", detail=detail_ok if ok else detail_fail))

    # --- 1. Machine rules ---
    if "disable_tty" in rules and rules["disable_tty"] is not None:
        want = bool(rules["disable_tty"])
        tty_conf = etc / "systemd" / "logind.conf.d" / "99-linux-ad-gpo-tty.conf"
        has_conf = tty_conf.is_file() and "NAutoVTs=0" in _read_text(tty_conf)
        add("disable_tty", has_conf == want, f"NAutoVTs=0 present={has_conf}", f"expected present={want}, got {has_conf}")

    if "disable_sleep" in rules and rules["disable_sleep"] is not None:
        want = bool(rules["disable_sleep"])
        sleep_conf = etc / "systemd" / "sleep.conf.d" / "99-linux-ad-gpo-no-sleep.conf"
        has_conf = sleep_conf.is_file() and "AllowSuspend=no" in _read_text(sleep_conf)
        add("disable_sleep", has_conf == want, f"no-sleep drop-in present={has_conf}", f"expected present={want}, got {has_conf}")

    if "disable_faillock" in rules and rules["disable_faillock"] is not None:
        fc = etc / "security" / "faillock.conf"
        txt = _read_text(fc)
        if bool(rules["disable_faillock"]):
            add("disable_faillock", "deny = 0" in txt, "faillock deny = 0", f"missing 'deny = 0' in {fc}")
        else:
            deny_n = int(rules.get("faillock_deny") or 5)
            add("disable_faillock", f"deny = {deny_n}" in txt, f"faillock deny = {deny_n}", f"missing 'deny = {deny_n}' in {fc}")

    if "disable_baloo" in rules and rules["disable_baloo"] is not None:
        want = bool(rules["disable_baloo"])
        brc = etc / "xdg" / "baloofilerc"
        has_off = brc.is_file() and "Indexing-Enabled=false" in _read_text(brc)
        add("disable_baloo", has_off == want, f"baloofilerc disabled={has_off}", f"expected disabled={want}, got {has_off}")

    if "kwin_low_effects" in rules and rules["kwin_low_effects"] is not None:
        want = bool(rules["kwin_low_effects"])
        krc = etc / "xdg" / "kwinrc"
        has_low = krc.is_file() and "blurEnabled=false" in _read_text(krc)
        add("kwin_low_effects", has_low == want, f"kwinrc low_effects={has_low}", f"expected {want}, got {has_low}")

    if "scheduled_shutdown" in rules and rules["scheduled_shutdown"] is not None:
        want = bool(rules["scheduled_shutdown"])
        tmr = etc / "systemd" / "system" / "linux-ad-gpo-poweroff.timer"
        if want:
            hhmm = str(rules.get("scheduled_shutdown_time") or "19:00").strip()
            ok = tmr.is_file() and f"{hhmm}:00" in _read_text(tmr)
            add("scheduled_shutdown", ok, f"timer scheduled at {hhmm}", f"timer missing or time != {hhmm}")
        else:
            add("scheduled_shutdown", not tmr.exists(), "poweroff timer absent", f"timer still exists: {tmr}")

    if rules.get("sddm_theme_style") or (rules.get("sddm_login_wallpaper") is True and rules.get("sddm_login_wallpaper_fit")):
        ov = sddm_dir / "theme.conf.user"
        txt = _read_text(ov)
        if rules.get("sddm_theme_style"):
            st = str(rules["sddm_theme_style"]).strip().lower()
            add("sddm_theme_style", f"themeStyle={st}" in txt, f"theme.conf.user has themeStyle={st}", f"missing themeStyle={st} in {ov}")
        if rules.get("sddm_login_wallpaper") is True and rules.get("sddm_login_wallpaper_fit"):
            fit = normalize_wallpaper_fit(rules["sddm_login_wallpaper_fit"])
            if fit:
                add("sddm_login_wallpaper_fit", f"backgroundFillMode={fit}" in txt, f"backgroundFillMode={fit}", f"missing backgroundFillMode={fit}")

    if rules.get("sddm_login_wallpaper") is True and rules.get("sddm_login_wallpaper_path"):
        has_img = (bg_dir / "sddm-login.jpg").is_file()
        add("sddm_login_wallpaper", has_img, f"{bg_dir / 'sddm-login.jpg'} present", "sddm-login.jpg missing")
        results.append(CheckResult("sddm_login_wallpaper", "MANUAL", "Visually verify SDDM greeter background & theme preset."))

    if rules.get("flatpak_enabled") is True and isinstance(rules.get("flatpak_apps"), list):
        fp_file = Path(config.run_dir) / "flatpak-desired.json"
        fp_data = _read_json(fp_file)
        add("flatpak_apps", bool(fp_data.get("apps")), f"{len(fp_data.get('apps') or [])} apps queued in {fp_file}", f"missing/empty {fp_file}")

    if "sudo_groups_enabled" in rules and rules["sudo_groups_enabled"] is not None:
        sudo_file = etc / "sudoers.d" / SUDOERS_DROPIN_NAME
        if rules.get("sudo_groups_enabled") is True and isinstance(rules.get("sudo_groups"), list) and rules["sudo_groups"]:
            txt = _read_text(sudo_file)
            mode_ok = sudo_file.is_file() and (sudo_file.stat().st_mode & 0o777) == 0o440
            missing = []
            for item in rules["sudo_groups"]:
                grp = item.get("group") if isinstance(item, dict) else str(item)
                nopw = bool(item.get("nopasswd", False)) if isinstance(item, dict) else False
                spec = format_sudoers_group(str(grp or ""))
                expected = f"{spec} ALL=(ALL:ALL) {'NOPASSWD: ALL' if nopw else 'ALL'}"
                if spec and expected not in txt:
                    missing.append(expected)
            add("sudo_groups", mode_ok and not missing, f"{sudo_file} (0440) matches {len(rules['sudo_groups'])} group(s)", f"mode_ok={mode_ok}, missing={missing}")
        else:
            add("sudo_groups", not sudo_file.exists(), f"{sudo_file} cleanly removed", f"{sudo_file} still exists")

    if rules.get("printers_enabled") is True and isinstance(rules.get("printers"), list) and rules["printers"]:
        mp_file = Path(config.cache_dir) / "managed-printers.json"
        mp = _read_json(mp_file)
        queues = mp.get("queues") if isinstance(mp.get("queues"), dict) else {}
        wanted = [str(p.get("name") or "") for p in rules["printers"] if isinstance(p, dict) and p.get("name")]
        missing = [n for n in wanted if n not in queues]
        if not missing:
            add("printers", True, f"{len(wanted)} CUPS printer(s) managed in {mp_file}", "")
        else:
            add("printers", False, "", f"missing managed printers: {missing}")

    # --- 2. Managed browsers ---
    chrome_pol: dict[str, Any] = {}
    for cdir in config.chrome_policy_dirs:
        p = Path(cdir) / "10-linux-ad-gpo.json"
        if p.is_file():
            chrome_pol = _read_json(p)
            break
    ff_pol = _read_json(config.firefox_dropin_dir / "10-core.json")

    browser_checks = [
        ("block_incognito", lambda: chrome_pol.get("IncognitoModeAvailability") == 1 and ff_pol.get("DisablePrivateBrowsing") is True),
        ("block_devtools", lambda: chrome_pol.get("DeveloperToolsAvailability") == 2 and ff_pol.get("DisableDeveloperTools") is True),
        ("block_add_person", lambda: chrome_pol.get("BrowserAddPersonEnabled") is False),
        ("safe_search", lambda: chrome_pol.get("ForceGoogleSafeSearch") is True and chrome_pol.get("ForceYouTubeRestrict") == 2),
        ("disable_doh", lambda: chrome_pol.get("DnsOverHttpsMode") == "off" and (ff_pol.get("DNSOverHTTPS") or {}).get("Enabled") is False),
        ("block_extensions", lambda: chrome_pol.get("ExtensionInstallBlocklist") == ["*"] and ff_pol.get("BlockAboutAddons") is True),
        ("browser_url_blocklist", lambda: bool(chrome_pol.get("URLBlocklist") or chrome_pol.get("URLAllowlist"))),
        ("browser_homepage", lambda: bool(chrome_pol.get("HomepageLocation") or chrome_pol.get("ManagedBookmarks"))),
    ]
    for rkey, fn in browser_checks:
        if rules.get(rkey) is True:
            add(rkey, fn(), "Chrome & Firefox managed JSON verified", "expected key missing in managed browser policy JSON")

    # --- 3. User Kiosk, Guards, Polkit USB/Network, Lockscreen, Desktop Wallpaper, Shares ---
    live_mode = str(etc_dir) == "/etc"
    if username and xdg_user is not None and guards_user is not None:
        kde_txt = _read_text(xdg_user / "kdeglobals")
        if live_mode and uid >= 1000 and kde_txt:
            # Verify running plasmashell actually loaded the per-user XDG overlay
            ps_env_ok: bool | None = None
            try:
                for proc_dir in Path("/proc").iterdir():
                    if not proc_dir.name.isdigit():
                        continue
                    try:
                        if proc_dir.stat().st_uid != uid:
                            continue
                        if (proc_dir / "comm").read_text(encoding="utf-8", errors="ignore").strip() != "plasmashell":
                            continue
                        env_raw = (proc_dir / "environ").read_bytes().decode("utf-8", errors="ignore")
                        xdg_vals = [e.split("=", 1)[1] for e in env_raw.split("\0") if e.startswith("XDG_CONFIG_DIRS=")]
                        ps_env_ok = any(str(xdg_user) in v.split(":") for v in xdg_vals)
                        break
                    except OSError:
                        continue
            except OSError:
                ps_env_ok = None
            if ps_env_ok is not None:
                add(
                    "xdg_session.env",
                    ps_env_ok,
                    f"running plasmashell has {xdg_user} in XDG_CONFIG_DIRS",
                    f"running plasmashell is MISSING {xdg_user} in XDG_CONFIG_DIRS",
                )

        for rkey, expected_lines in (*ACTION_MAP.items(), *KCM_MAP.items()):
            if rules.get(rkey) is True:
                ok = all(ln in kde_txt for ln in expected_lines)
                add(rkey, ok, f"locked in {xdg_user / 'kdeglobals'}", f"missing {expected_lines[0]} in kdeglobals")

        if rules.get("kiosk_run_command") is True:
            sc_ok = "_launch[$i]=none" in _read_text(xdg_user / "kglobalshortcutsrc")
            dt_ok = "Exec=/bin/true" in _read_text(xdg_user / "share" / "applications" / "org.kde.krunner.desktop")
            add("kiosk_run_command.silent", sc_ok and dt_ok, "kglobalshortcutsrc + silent krunner .desktop OK", "missing silent KRunner overlay")
            results.append(CheckResult("kiosk_run_command", "MANUAL", "Press Alt+F2 / Meta+Space and verify KRunner does not open."))

        for rkey, app_bin, desk_file in (
            ("block_terminal_apps", "konsole", "org.kde.konsole.desktop"),
            ("disable_discover", "plasma-discover", "org.kde.discover.desktop"),
            ("block_systemsettings", "systemsettings", "org.kde.systemsettings.desktop"),
        ):
            if rules.get(rkey) is True:
                g_ok = (guards_user / f"{app_bin}.core").is_file()
                h_ok = "Hidden=true" in _read_text(xdg_user / "share" / "applications" / desk_file)
                wrap_ok = (not live_mode) or os.access(f"/usr/local/bin/{app_bin}", os.X_OK)
                add(
                    f"{rkey}.guard",
                    g_ok and h_ok and wrap_ok,
                    f"{app_bin}.core + hidden {desk_file} + /usr/local/bin/{app_bin} OK",
                    f"guard={g_ok}, hidden={h_ok}, wrapper={wrap_ok}",
                )

        if "block_usb_storage" in rules and rules["block_usb_storage"] is not None and uid >= 1000:
            want = bool(rules["block_usb_storage"])
            st_file = config.state_dir / f"{uid}.json"
            st_data = _read_json(st_file)
            add("block_usb_storage", st_data.get("block_usb_storage") is want, f"Polkit state={want} ({st_file})", f"expected {want} in {st_file}")

        if rules.get("kcm_networkmanagement") is True and uid >= 1000:
            st_file = config.state_dir / f"{uid}.json"
            st_data = _read_json(st_file)
            st_ok = st_data.get("block_network") is True
            polkit_rule = Path(etc_dir) / "polkit-1" / "rules.d" / "49-linux-ad-gpo-network.rules"
            rule_ok = polkit_rule.is_file()
            nm_ok = True
            nm_detail = ""
            if live_mode and shutil.which("nmcli"):
                try:
                    cp = subprocess.run(
                        ["su", "-s", "/bin/sh", "-c", "nmcli general permissions", username],
                        capture_output=True, text=True, timeout=5, check=False,
                    )
                    if cp.returncode == 0 and cp.stdout:
                        perms = dict(
                            line.split()[:2]
                            for line in cp.stdout.splitlines()
                            if line.startswith("org.freedesktop.NetworkManager.") and len(line.split()) >= 2
                        )
                        ctrl = perms.get("org.freedesktop.NetworkManager.network-control", "")
                        nm_ok = ctrl == "no"
                        nm_detail = f", nmcli network-control={ctrl or '?'}"
                except Exception:
                    pass
            add(
                "kcm_networkmanagement.polkit",
                st_ok and rule_ok and nm_ok,
                f"Polkit block_network=True + 49-linux-ad-gpo-network.rules{nm_detail}",
                f"state={st_ok}, rule={rule_ok}{nm_detail}",
            )

        if rules.get("lockscreen_wallpaper") is True and rules.get("lockscreen_wallpaper_path"):
            ltxt = _read_text(xdg_user / "kscreenlockerrc")
            fit_int = resolve_plasma_fill_mode(rules.get("lockscreen_wallpaper_fit"))
            ok = (
                "WallpaperPlugin[$i]=org.kde.image" in ltxt
                and "Image[$i]=file://" in ltxt
                and f"FillMode[$i]={fit_int}" in ltxt
                and f"Color[$i]={DEFAULT_WALLPAPER_BG_COLOR}" in ltxt
            )
            add("lockscreen_wallpaper", ok, f"kscreenlockerrc FillMode={fit_int}, Color={DEFAULT_WALLPAPER_BG_COLOR}", "kscreenlockerrc missing wallpaper/FillMode/Color")
            results.append(CheckResult("lockscreen_wallpaper", "MANUAL", "Lock screen and visually verify background scaling & dark fill."))

        if rules.get("desktop_wallpaper") is True and rules.get("desktop_wallpaper_path"):
            dconf_txt = _read_text(Path(etc_dir) / "dconf" / "db" / "gpo.d" / "00-linux-ad-gpo")
            is_gnome_only = live_mode and (shutil.which("gnome-shell") is not None) and (shutil.which("plasmashell") is None)
            if is_gnome_only or ("picture-uri='file:///usr/local/share/backgrounds/gpo-desktop-" in dconf_txt and not (uhome and (Path(uhome) / ".config" / "plasma-org.kde.plasma.desktop-appletsrc").is_file())):
                ok = "picture-uri='file:///usr/local/share/backgrounds/gpo-desktop-" in dconf_txt
                add("desktop_wallpaper", ok, "dconf GPO desktop wallpaper locked", "gpo-desktop wallpaper not found in /etc/dconf/db/gpo.d/00-linux-ad-gpo")
                results.append(CheckResult("desktop_wallpaper", "MANUAL", "Visually verify GNOME desktop wallpaper."))
            else:
                if uhome:
                    atxt = _read_text(Path(uhome) / ".config" / "plasma-org.kde.plasma.desktop-appletsrc")
                    fit_int = resolve_plasma_fill_mode(rules.get("desktop_wallpaper_fit"))
                    ok = "gpo-desktop-" in atxt and (f"FillMode={fit_int}" in atxt or fit_int == 2)
                    add("desktop_wallpaper", ok, f"appletsrc GPO wallpaper present (FillMode={fit_int})", "gpo-desktop wallpaper not found in appletsrc")
                results.append(CheckResult("desktop_wallpaper", "MANUAL", "Visually verify Plasma desktop wallpaper & Fit/Center dark fill."))

        # GNOME dconf & binary guards verification when running on GNOME
        if live_mode and shutil.which("gnome-shell") is not None:
            dconf_txt = _read_text(Path(etc_dir) / "dconf" / "db" / "gpo.d" / "00-linux-ad-gpo")
            dconf_locks = _read_text(Path(etc_dir) / "dconf" / "db" / "gpo.d" / "locks" / "00-linux-ad-gpo")
            for rkey, kv, lock_path in (
                ("kiosk_lock_screen", "disable-lock-screen=true", "/org/gnome/desktop/lockdown/disable-lock-screen"),
                ("kiosk_user_switching", "disable-user-switching=true", "/org/gnome/desktop/lockdown/disable-user-switching"),
                ("block_terminal_apps", "disable-command-line=true", "/org/gnome/desktop/lockdown/disable-command-line"),
            ):
                if rules.get(rkey) is True:
                    ok = (kv in dconf_txt) and (lock_path in dconf_locks)
                    add(f"gnome.dconf.{rkey}", ok, f"{kv} locked in dconf", f"missing {kv} or lock {lock_path}")
            for rkey, bins in (
                ("block_terminal_apps", ("kgx", "gnome-terminal", "ptyxis")),
                ("disable_discover", ("gnome-software",)),
                ("block_systemsettings", ("gnome-control-center",)),
            ):
                if rules.get(rkey) is True:
                    present_bins = [b for b in bins if os.path.exists(f"/usr/bin/{b}")]
                    if present_bins:
                        ok = all((guards_user / f"{b}.core").is_file() and os.access(f"/usr/local/bin/{b}", os.X_OK) for b in present_bins)
                        add(f"gnome.guard.{rkey}", ok, f"guards + wrappers OK ({', '.join(present_bins)})", f"missing guard/wrapper for {present_bins}")

        if isinstance(rules.get("logon_scripts"), list) and rules["logon_scripts"]:
            sdir = xdg_user / "logon-scripts"
            present = sorted(p.name for p in sdir.glob("*.sh")) if sdir.is_dir() else []
            add("logon_scripts", len(present) > 0, f"materialized: {', '.join(present)}", f"no scripts in {sdir}")

        if isinstance(rules.get("shared_resources"), list) and rules["shared_resources"]:
            cur_mounts = mounts if mounts is not None else read_proc_mounts()
            for sr in rules["shared_resources"]:
                if not isinstance(sr, dict) or sr.get("enabled", True) is False:
                    continue
                proto = str(sr.get("protocol") or "smb").lower()
                src = str(sr.get("source") or "").strip()
                name = str(sr.get("name") or src.rstrip("/").split("/")[-1]).strip()
                mode = "rw" if str(sr.get("mode") or "ro").lower() == "rw" else "ro"
                mnt_str = str(config.shares_base / username / name)
                m = cur_mounts.get(mnt_str)
                link_ok = (Path(uhome) / "Shares" / name).is_symlink() if uhome else True
                sec_ok = True
                if m and proto == "nfs":
                    want_sec = normalize_nfs_sec(sr.get("sec"))
                    sec_opts = {o for o in m.get("opts", set()) if o.startswith("sec=")}
                    if sec_opts and f"sec={want_sec}" not in sec_opts:
                        sec_ok = False
                ok = bool(m) and (mode in m.get("opts", set())) and sec_ok and link_ok
                add(f"share:{name}", ok, f"{proto} mounted ({mode}) -> ~/Shares/{name}", f"mounted={bool(m)}, link={link_ok}, sec_ok={sec_ok}")

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="verify-gpo.py",
        description="Verify effective linux-ad-gpo policies currently applied on this workstation.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  All automated checks passed\n"
            "  1  One or more applied rules failed verification\n"
            "  2  Could not reach Core API or read GPO payload\n\n"
            "Examples:\n"
            "  sudo python3 tools/verify-gpo.py\n"
            "  sudo python3 tools/verify-gpo.py --user j.doe --json\n\n"
            "See also: man linux-ad-gpo(8)"
        ),
    )
    parser.add_argument("--config", default=None, help="Path to agent.conf (default: /etc/linux-ad-gpo/agent.conf)")
    parser.add_argument("--gpo-json", default=None, help="Read effective GPO JSON from file instead of Core API")
    parser.add_argument("--user", default=None, help="Target username (auto-detected from active session if omitted)")
    parser.add_argument("--etc", default="/etc", help="Alternate /etc root for offline/unit testing")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON report")
    args = parser.parse_args()

    cfg = AgentConfig.from_file(args.config)
    user = args.user
    uid = 0
    uhome = ""
    if not user:
        user, uid = detect_active_session()
    if user:
        try:
            pw = pwd.getpwnam(user)
            uid = pw.pw_uid
            uhome = pw.pw_dir
        except KeyError:
            pass

    if args.gpo_json:
        gpo = _read_json(Path(args.gpo_json))
    else:
        client = CoreApiClient(cfg)
        gpo, err = client.fetch_gpo(cfg.hostname_short, user or "", timeout=4.0)
        if not gpo:
            sys.stderr.write(f"ERROR: Could not fetch GPO ({err})\n")
            return 2

    rules = gpo.get("rules") if isinstance(gpo.get("rules"), dict) else {}
    results = verify_effective_rules(rules, config=cfg, username=user or "", uid=uid, uhome=uhome, etc_dir=args.etc)

    passed = sum(1 for r in results if r.status == "PASS")
    failed = sum(1 for r in results if r.status == "FAIL")
    manual = sum(1 for r in results if r.status == "MANUAL")

    if args.json:
        print(json.dumps({
            "ok": failed == 0,
            "host": cfg.hostname_short,
            "user": user or "",
            "policies": gpo.get("policies") or [],
            "summary": {"pass": passed, "fail": failed, "manual": manual},
            "checks": [{"rule": r.rule, "status": r.status, "detail": r.detail} for r in results],
        }, indent=2))
    else:
        print(f"Host: {cfg.hostname_short} | User: {user or '(none)'} | Policies: {', '.join(gpo.get('policies') or []) or 'None'}")
        print("-" * 78)
        for r in results:
            print(f"[{r.status:6s}] {r.rule:32s} {r.detail}")
        print("-" * 78)
        print(f"Summary: {passed} PASS, {failed} FAIL, {manual} MANUAL visual checks")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
