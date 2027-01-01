# SPDX-License-Identifier: GPL-3.0-or-later
"""KDE Plasma 6 reversible XDG Kiosk overlays, core execution guards, and per-user GPO state."""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import AgentConfig
from .system_rules import DEFAULT_WALLPAPER_BG_COLOR, resolve_plasma_fill_mode

ACTION_MAP: dict[str, list[str]] = {
    "kiosk_unlocked_desktop": ["plasma/plasmashell/unlockedDesktop[$i]=false"],
    "kiosk_configure_locked": ["plasma/allow_configure_when_locked[$i]=false"],
    "kiosk_config_desktop": ["action/configdesktop[$i]=false", "action/options_configure[$i]=false"],
    "kiosk_menuedit": ["action/menuedit[$i]=false"],
    "kiosk_movable_toolbars": ["movable_toolbars[$i]=false"],
    "kiosk_editable_toolbars": ["editable_toolbars[$i]=false"],
    "kiosk_config_toolbars": ["action/options_configure_toolbars[$i]=false"],
    "kiosk_config_keybinding": ["action/options_configure_keybinding[$i]=false"],
    "kiosk_show_menubar": ["action/options_show_menubar[$i]=false"],
    "kiosk_run_command": ["action/run_command[$i]=false", "run_command[$i]=false"],
    "kiosk_shell_access": ["action/shell_access[$i]=false", "shell_access[$i]=false"],
    "block_terminal_apps": ["action/shell_access[$i]=false", "shell_access[$i]=false"],
    "kiosk_lock_screen": ["action/lock_screen[$i]=false", "lock_screen[$i]=false"],
    "kiosk_user_switching": [
        "action/switch_user[$i]=false",
        "switch_user[$i]=false",
        "user_switching[$i]=false",
        "action/start_new_session[$i]=false",
        "start_new_session[$i]=false",
    ],
    "kiosk_start_new_session": ["action/start_new_session[$i]=false", "start_new_session[$i]=false"],
}

KCM_MAP: dict[str, list[str]] = {
    "kcm_networkmanagement": ["kcm_networkmanagement[$i]=false", "kcm_networkmanagement.desktop[$i]=false"],
    "kcm_kscreen": ["kcm_kscreen[$i]=false", "kcm_kscreen.desktop[$i]=false"],
    "kcm_powerdevil": ["kcm_powerdevilprofilesconfig[$i]=false", "kcm_powerdevilprofilesconfig.desktop[$i]=false"],
    "kcm_users": ["kcm_users[$i]=false", "kcm_users.desktop[$i]=false"],
    "kcm_keys": ["kcm_keys[$i]=false", "kcm_keys.desktop[$i]=false"],
    "kcm_autostart": ["kcm_autostart[$i]=false", "kcm_autostart.desktop[$i]=false"],
}

TERMINAL_DESKTOPS = (
    "org.kde.konsole.desktop", "konsole.desktop", "xterm.desktop", "uxterm.desktop",
    "kitty.desktop", "alacritty.desktop", "org.gnome.Terminal.desktop", "org.gnome.Ptyxis.desktop",
    "org.gnome.Console.desktop",
)

DISCOVER_APPS = (
    "org.kde.discover.desktop",
    "org.kde.discover.urlhandler.desktop",
    "org.kde.discover.flatpak.desktop",
    "org.kde.discover.snap.desktop",
    "org.kde.discover.appstreampreview.desktop",
    "org.kde.discover.notifier.desktop",
    "org.kde.discover.apt.urlhandler.desktop",
    "org.kde.discover.flatpak.urlhandler.desktop",
    "org.kde.discover.snap.urlhandler.desktop",
    "org.gnome.Software.desktop",
)

DISCOVER_AUTOSTART = (
    "org.kde.discover.notifier.desktop",
    "org.kde.kdeconnect.daemon.desktop",
)

SYSSETTINGS_APPS = (
    "systemsettings.desktop",
    "kdesystemsettings.desktop",
    "org.kde.systemsettings.desktop",
    "org.gnome.Settings.desktop",
    "gnome-control-center.desktop",
)

KRUNNER_APPS = (
    "org.kde.krunner.desktop",
    "krunner.desktop",
)

# Unmanaged browsers lacking enterprise policy support (hidden while browser restrictions are active, R-24)
UNMANAGED_BROWSER_APPS = (
    "org.gnome.Epiphany.desktop",
    "epiphany.desktop",
)

BROWSER_RESTRICTION_RULES = (
    "block_incognito",
    "block_devtools",
    "block_add_person",
    "safe_search",
    "disable_doh",
    "block_extensions",
    "browser_url_blocklist",
)

KRUNNER_SHORTCUTS_CONTENT = (
    "[services][org.kde.krunner.desktop]\n"
    "_launch[$i]=none\n"
    "RunClipboard[$i]=none\n"
    "\n"
    "[org.kde.krunner.desktop]\n"
    "_launch[$i]=none,none,KRunner\n"
    "RunClipboard[$i]=none,none,Run command on clipboard contents\n"
)

KRUNNER_DBUS_COMPONENT_PATH = "/component/org_kde_krunner_desktop"


def _query_krunner_shortcut_infos(base_cmd: list[str]) -> list[tuple[str, str, str, str, list[int], list[int]]]:
    """Read (comp, act, comp_friendly, act_friendly, active_keys, default_keys) from KGlobalAccel."""
    try:
        q = subprocess.run(
            base_cmd + [
                "--json=short", "call", "org.kde.kglobalaccel",
                KRUNNER_DBUS_COMPONENT_PATH, "org.kde.kglobalaccel.Component", "allShortcutInfos",
            ],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if q.returncode != 0:
            return []
        data = json.loads(q.stdout or "{}").get("data") or []
        raw_entries = data[0] if data and isinstance(data[0], list) else []
    except Exception:
        return []

    out: list[tuple[str, str, str, str, list[int], list[int]]] = []
    for entry in raw_entries:
        if not isinstance(entry, list) or len(entry) < 8:
            continue
        act, act_f, comp, comp_f = str(entry[0]), str(entry[1]), str(entry[2]), str(entry[3])
        active_keys = [int(k) for k in entry[6]] if isinstance(entry[6], list) else []
        default_keys = [int(k) for k in entry[7]] if isinstance(entry[7], list) else []
        if comp and act:
            out.append((comp, act, comp_f, act_f, active_keys, default_keys))
    return out


def _sync_krunner_shortcuts_dbus(
    config: AgentConfig,
    *,
    uid: int,
    gid: int,
    username: str,
    udir: Path,
    block_krunner: bool,
) -> bool:
    """Clear or restore KRunner global shortcuts live via org.kde.kglobalaccel D-Bus.

    Queries ``allShortcutInfos`` dynamically (locale-independent, works on Plasma 6
    Wayland ``kwin_wayland`` and X11) and snapshots original user keys before clearing
    so reverting restores user customizations or KRunner defaults cleanly.
    """
    if uid < 1000 or not os.path.exists(f"/run/user/{uid}/bus"):
        return False

    cache_dir = Path(config.cache_dir)
    persist_marker = cache_dir / f"krunner-shortcuts-blocked-{uid}"
    runtime_marker = udir / ".krunner_dbus_blocked"
    base_cmd = [
        "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups",
        "env", f"USER={username}", f"XDG_RUNTIME_DIR=/run/user/{uid}",
        f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
        "busctl", "--user",
    ]

    if block_krunner:
        if runtime_marker.is_file() and persist_marker.is_file():
            return False
        infos = _query_krunner_shortcut_infos(base_cmd)
        if not infos:
            return False
        saved_keys: dict[str, list[int]] = {}
        ok_any = False
        for comp, act, comp_f, act_f, active_keys, default_keys in infos:
            if active_keys:
                saved_keys[act] = active_keys
            elif default_keys:
                saved_keys[act] = default_keys
            try:
                proc = subprocess.run(
                    base_cmd + [
                        "call", "org.kde.kglobalaccel", "/kglobalaccel",
                        "org.kde.KGlobalAccel", "setForeignShortcut",
                        "asai", "4", comp, act, comp_f, act_f, "0",
                    ],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                )
                if proc.returncode == 0:
                    ok_any = True
            except Exception:
                pass
        if ok_any:
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                if not persist_marker.is_file():
                    persist_marker.write_text(json.dumps(saved_keys) + "\n", encoding="utf-8")
                _write_text_if_changed(runtime_marker, "1\n", gid)
            except OSError:
                pass
        return ok_any

    runtime_marker.unlink(missing_ok=True)
    if not persist_marker.is_file():
        return False

    saved_map: dict[str, list[int]] = {}
    try:
        raw_saved = json.loads(persist_marker.read_text(encoding="utf-8"))
        if isinstance(raw_saved, dict):
            saved_map = {str(k): [int(x) for x in v] for k, v in raw_saved.items() if isinstance(v, list)}
    except Exception:
        saved_map = {}

    infos = _query_krunner_shortcut_infos(base_cmd)
    if not infos:
        return False

    restored_any = False
    for comp, act, comp_f, act_f, active_keys, default_keys in infos:
        if active_keys:
            restored_any = True
            continue
        target_keys = saved_map.get(act) or default_keys
        if not target_keys:
            continue
        try:
            r = subprocess.run(
                base_cmd + [
                    "call", "org.kde.kglobalaccel", "/kglobalaccel",
                    "org.kde.KGlobalAccel", "setForeignShortcut",
                    "asai", "4", comp, act, comp_f, act_f, str(len(target_keys)),
                    *[str(k) for k in target_keys],
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
            )
            if r.returncode == 0:
                restored_any = True
        except Exception:
            pass
    if restored_any:
        persist_marker.unlink(missing_ok=True)
    return restored_any


def _safe_chown(path: Path, uid: int, gid: int) -> None:
    if os.geteuid() == 0:
        try:
            os.chown(path, uid, gid)
        except OSError:
            pass


def resolve_xdg_layer_dirs(
    username: str,
    fallback_dir: Path,
    *,
    layers_dir: str | Path = "/etc/linux-ad-gpo/xdg-layers.d",
) -> tuple[str, str]:
    """Build Contract v1 XDG_CONFIG_DIRS & XDG_DATA_DIRS from xdg-layers.d/*.conf (R-21)."""
    cfg_layers: list[str] = []
    data_layers: list[str] = []
    ldir = Path(layers_dir)
    if ldir.is_dir():
        for conf in sorted(ldir.glob("*.conf")):
            try:
                for raw in conf.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    expanded = line.replace("${USER}", username).replace("$USER", username)
                    if expanded and expanded not in cfg_layers:
                        cfg_layers.append(expanded)
                        data_layers.append(f"{expanded}/share")
            except OSError:
                continue
    fb = str(fallback_dir)
    if fb not in cfg_layers:
        cfg_layers.append(fb)
        data_layers.append(f"{fb}/share")
    xdg_cfg = ":".join([*cfg_layers, "/etc/xdg"])
    xdg_data = ":".join([*data_layers, "/var/lib/flatpak/exports/share", "/usr/local/share", "/usr/share"])
    return xdg_cfg, xdg_data


def _write_text_if_changed(path: Path, text: str, gid: int, mode: int = 0o640) -> bool:
    old = path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else None
    if old == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    _safe_chown(tmp, 0, gid)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return True


def _set_core_guard(guards_user_dir: Path, app: str, active: bool, message: str, gid: int) -> None:
    """Manage Contract v1 core guard file /run/linux-ad-gpo/guards/$USER/<app>.core.

    Never touches guard files owned by extensions (e.g. <app>.<ext-id>).
    """
    guard_file = guards_user_dir / f"{app}.core"
    if active:
        guards_user_dir.mkdir(parents=True, exist_ok=True)
        _safe_chown(guards_user_dir, 0, gid)
        os.chmod(guards_user_dir, 0o750)
        _write_text_if_changed(guard_file, message.strip() + "\n", gid, mode=0o640)
    else:
        guard_file.unlink(missing_ok=True)


def write_user_policy_state(config: AgentConfig, uid: int, gid: int, username: str, rules: dict[str, Any], rules_hash: str = "") -> Path:
    """Persist resolved per-user GPO state for Polkit rules (USB & NetworkManager)."""
    state_dir = config.state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o755)
    target = state_dir / f"{uid}.json"
    payload = {
        "uid": uid,
        "user": username,
        "block_usb_storage": bool(rules.get("block_usb_storage") is True),
        "block_network": bool(rules.get("kcm_networkmanagement") is True),
        "rules_hash": rules_hash,
    }
    tmp = state_dir / f".{uid}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _safe_chown(tmp, 0, 0)
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
    return target


def sync_kde_kiosk_and_guards(
    config: AgentConfig,
    *,
    uid: int,
    gid: int,
    username: str,
    rules: dict[str, Any],
    pam_mode: bool = False,
    rules_hash: str = "",
    lockscreen_wallpaper_path: str = "",
    lockscreen_wallpaper_fit: str = "",
) -> dict[str, bool]:
    """Render reversible XDG overlays, kscreenlockerrc, logon-scripts, and core execution guards."""
    base = config.xdg_base
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o755)
    udir = base / username
    udir.mkdir(parents=True, exist_ok=True)
    _safe_chown(udir, 0, gid)
    os.chmod(udir, 0o750)

    # 1. kdeglobals (per-key [$i] so higher-priority extension layers in xdg-layers.d/ can still override)
    actions = list(dict.fromkeys(item for k, items in ACTION_MAP.items() if rules.get(k) is True for item in items))
    kcms = list(dict.fromkeys(item for k, items in KCM_MAP.items() if rules.get(k) is True for item in items))
    kdeglobals = udir / "kdeglobals"
    if actions or kcms:
        lines: list[str] = []
        if actions:
            lines.append("[KDE Action Restrictions]")
            lines.extend(actions)
            lines.append("")
        if kcms:
            lines.append("[KDE Control Module Restrictions]")
            lines.extend(kcms)
            lines.append("")
        _write_text_if_changed(kdeglobals, "\n".join(lines), gid)
    else:
        kdeglobals.unlink(missing_ok=True)

    # 2. kscreenlockerrc (autolock/timeout + reversible lockscreen wallpaper overlay)
    lock_rc = udir / "kscreenlockerrc"
    lock_changed = False
    auto_lock = rules.get("screen_lock_autolock")
    lock_sections: list[str] = []
    if auto_lock is True:
        raw_lock_min = rules.get("screen_lock_timeout_minutes")
        if raw_lock_min is None or str(raw_lock_min).strip() == "":
            l_min = 10
        else:
            try:
                l_min = max(0, min(480, int(raw_lock_min)))
            except (TypeError, ValueError):
                l_min = 10
        if l_min == 0:
            lock_sections.append("[Daemon]\nAutolock[$i]=false\nLockOnResume[$i]=false\n")
        else:
            lock_sections.append(f"[Daemon]\nAutolock[$i]=true\nTimeout[$i]={l_min}\nLockOnResume[$i]=true\n")
    elif auto_lock is False or rules.get("kiosk_lock_screen") is True:
        lock_sections.append("[Daemon]\nAutolock[$i]=false\nLockOnResume[$i]=false\n")

    if lockscreen_wallpaper_path:
        lock_fill_int = resolve_plasma_fill_mode(lockscreen_wallpaper_fit)
        lock_sections.append(
            "[Greeter]\n"
            "WallpaperPlugin[$i]=org.kde.image\n\n"
            "[Greeter][Wallpaper][org.kde.image][General]\n"
            f"Image[$i]=file://{lockscreen_wallpaper_path}\n"
            f"FillMode[$i]={lock_fill_int}\n"
            f"Color[$i]={DEFAULT_WALLPAPER_BG_COLOR}\n"
        )

    want_lock: str | None = "\n".join(lock_sections) if lock_sections else None

    if want_lock is not None:
        lock_changed = _write_text_if_changed(lock_rc, want_lock, gid)
    elif lock_rc.exists():
        lock_rc.unlink()
        lock_changed = True

    if lock_changed and not pam_mode and uid >= 1000 and os.path.exists(f"/run/user/{uid}/bus"):
        for obj_path in ("/org/freedesktop/ScreenSaver", "/ScreenSaver"):
            subprocess.run(
                [
                    "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups",
                    "env", f"USER={username}", f"XDG_RUNTIME_DIR=/run/user/{uid}",
                    f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
                    "busctl", "--user", "call", "org.freedesktop.ScreenSaver",
                    obj_path, "org.kde.screensaver", "configure",
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
            )

    # 2b. Silent KRunner global shortcuts suppression (R-12: XDG overlay + live D-Bus for Wayland/X11)
    shortcuts_rc = udir / "kglobalshortcutsrc"
    block_krunner = rules.get("kiosk_run_command") is True
    shortcuts_changed = False
    if block_krunner:
        shortcuts_changed = _write_text_if_changed(shortcuts_rc, KRUNNER_SHORTCUTS_CONTENT, gid)
    elif shortcuts_rc.exists():
        shortcuts_rc.unlink()
        shortcuts_changed = True

    if not pam_mode:
        if _sync_krunner_shortcuts_dbus(
            config, uid=uid, gid=gid, username=username, udir=udir, block_krunner=block_krunner
        ):
            shortcuts_changed = True

    # 3. Hidden .desktop overlays + Contract v1 execution guards (*.core)
    apps_dir = udir / "share" / "applications"
    autostart_dir = udir / "autostart"

    def _toggle_desktop_hides(
        enabled: bool,
        filenames: tuple[str, ...],
        display_name: str,
        target_dir: Path,
        *,
        silent_exec: bool = False,
    ) -> None:
        if enabled:
            (udir / "share").mkdir(parents=True, exist_ok=True)
            _safe_chown(udir / "share", 0, gid)
            os.chmod(udir / "share", 0o750)
            target_dir.mkdir(parents=True, exist_ok=True)
            _safe_chown(target_dir, 0, gid)
            os.chmod(target_dir, 0o750)
            if silent_exec:
                hide_txt = (
                    f"[Desktop Entry]\nType=Application\nName={display_name}\n"
                    "Exec=/bin/true\nDBusActivatable=false\nHidden=true\nNoDisplay=true\n"
                )
            else:
                hide_txt = (
                    f"[Desktop Entry]\nType=Application\nName={display_name}\n"
                    "Exec=/bin/false\nTryExec=/nonexistent\nHidden=true\nNoDisplay=true\n"
                )
            for df in filenames:
                _write_text_if_changed(target_dir / df, hide_txt, gid)
        elif target_dir.is_dir():
            for df in filenames:
                (target_dir / df).unlink(missing_ok=True)

    block_term = rules.get("block_terminal_apps") is True
    block_disc = rules.get("disable_discover") is True
    block_ss = rules.get("block_systemsettings") is True
    block_unmanaged_browsers = any(rules.get(k) is True for k in BROWSER_RESTRICTION_RULES)

    _toggle_desktop_hides(block_term, TERMINAL_DESKTOPS, "Terminal", apps_dir)
    _toggle_desktop_hides(block_disc, DISCOVER_APPS, "Discover", apps_dir)
    _toggle_desktop_hides(block_disc, DISCOVER_AUTOSTART, "Discover", autostart_dir)
    _toggle_desktop_hides(block_ss, SYSSETTINGS_APPS, "System Settings", apps_dir)
    _toggle_desktop_hides(block_krunner, KRUNNER_APPS, "KRunner", apps_dir, silent_exec=True)
    _toggle_desktop_hides(block_unmanaged_browsers, UNMANAGED_BROWSER_APPS, "Web", apps_dir)

    config.guards_base.mkdir(parents=True, exist_ok=True)
    os.chmod(config.guards_base, 0o755)
    guards_user_dir = config.guards_base / username
    for term_app in ("konsole", "kgx", "gnome-terminal", "ptyxis"):
        _set_core_guard(guards_user_dir, term_app, block_term, "Terminal access is disabled by Group Policy.", gid)
    for sw_app in ("plasma-discover", "gnome-software"):
        _set_core_guard(guards_user_dir, sw_app, block_disc, "Software Center is disabled by Group Policy.", gid)
    for ss_app in ("systemsettings", "gnome-control-center"):
        _set_core_guard(guards_user_dir, ss_app, block_ss, "System Settings is disabled by Group Policy.", gid)

    # 4. Logon scripts materialization
    scripts_dir = udir / "logon-scripts"
    logon_raw = rules.get("logon_scripts") if isinstance(rules.get("logon_scripts"), list) else []
    active_scripts: dict[str, str] = {}
    for item in logon_raw:
        if not isinstance(item, dict) or item.get("enabled", True) is False:
            continue
        sname = re.sub(r"[^A-Za-z0-9._-]+", "_", str(item.get("name") or "").strip()).strip("._-")[:48]
        scode = str(item.get("code") or "").replace("\r\n", "\n").replace("\r", "\n")
        if not sname or not scode.strip():
            continue
        if not scode.lstrip().startswith("#!"):
            scode = "#!/usr/bin/env bash\n" + scode
        if not scode.endswith("\n"):
            scode += "\n"
        active_scripts[f"{sname}.sh"] = scode

    if active_scripts:
        scripts_dir.mkdir(parents=True, exist_ok=True)
        _safe_chown(scripts_dir, 0, gid)
        os.chmod(scripts_dir, 0o750)
        for fname, scode in active_scripts.items():
            _write_text_if_changed(scripts_dir / fname, scode, gid, mode=0o750)
        for old_s in list(scripts_dir.glob("*.sh")):
            if old_s.name not in active_scripts:
                old_s.unlink(missing_ok=True)
    elif scripts_dir.is_dir():
        for old_s in list(scripts_dir.glob("*.sh")):
            old_s.unlink(missing_ok=True)

    # 5. Per-user state file for Polkit USB rule
    write_user_policy_state(config, uid, gid, username, rules, rules_hash=rules_hash)

    # 6. ksycoca6 cache refresh / PAM login cleanup
    if pam_mode:
        try:
            pw = pwd.getpwnam(username)
            cdir = Path(pw.pw_dir) / ".cache"
            if pw.pw_uid >= 1000 and cdir.is_dir():
                for cf in cdir.glob("ksycoca6*"):
                    cf.unlink(missing_ok=True)
            if rules.get("clean_downloads_on_login") is True and pw.pw_uid >= 1000 and str(pw.pw_dir).startswith("/home/"):
                uhome = Path(pw.pw_dir)
                for rel in ("Downloads", "Descargas", ".local/share/Trash/files", ".local/share/Trash/info"):
                    d = uhome / rel
                    if d.is_dir() and not d.is_symlink():
                        for child in list(d.iterdir()):
                            try:
                                if child.is_symlink() or child.is_file():
                                    child.unlink()
                                elif child.is_dir():
                                    shutil.rmtree(child, ignore_errors=True)
                            except OSError:
                                pass
        except Exception:
            pass
    elif uid >= 1000 and os.path.exists(f"/run/user/{uid}/bus"):
        try:
            sig_apps = sorted(
                p.name + ":" + p.read_text(encoding="utf-8", errors="ignore")
                for p in apps_dir.glob("*.desktop")
            ) if apps_dir.is_dir() else []
            new_sig = hashlib.sha256("\n".join(sig_apps).encode("utf-8")).hexdigest()
            sig_file = udir / ".apps_overlay_sig"
            old_sig = sig_file.read_text(encoding="utf-8", errors="ignore").strip() if sig_file.is_file() else ""
            if new_sig != old_sig:
                _write_text_if_changed(sig_file, new_sig, gid)
                pw = pwd.getpwnam(username)
                xdg_cfg, xdg_data = resolve_xdg_layer_dirs(username, udir)
                subprocess.run(
                    [
                        "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups",
                        "env", f"HOME={pw.pw_dir}", f"USER={username}", "LANG=C.UTF-8",
                        f"XDG_RUNTIME_DIR=/run/user/{uid}",
                        f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
                        f"XDG_DATA_DIRS={xdg_data}",
                        f"XDG_CONFIG_DIRS={xdg_cfg}",
                        "kbuildsycoca6", "--noincremental",
                    ],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
                )
        except Exception:
            pass

    return {
        "kdeglobals": kdeglobals.is_file(),
        "lock_changed": lock_changed,
        "shortcuts_changed": shortcuts_changed,
        "block_terminal": block_term,
        "block_discover": block_disc,
        "block_systemsettings": block_ss,
        "block_krunner": block_krunner,
        "block_unmanaged_browsers": block_unmanaged_browsers,
    }
