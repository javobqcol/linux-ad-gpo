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
    "kiosk_user_switching": ["action/switch_user[$i]=false", "switch_user[$i]=false", "user_switching[$i]=false"],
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
)

DISCOVER_AUTOSTART = (
    "org.kde.discover.notifier.desktop",
    "org.kde.kdeconnect.daemon.desktop",
)

SYSSETTINGS_APPS = ("systemsettings.desktop", "kdesystemsettings.desktop")


def _safe_chown(path: Path, uid: int, gid: int) -> None:
    if os.geteuid() == 0:
        try:
            os.chown(path, uid, gid)
        except OSError:
            pass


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
    """Persist resolved per-user GPO state for Polkit rules (49-linux-ad-gpo-usb.rules)."""
    state_dir = config.state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o755)
    target = state_dir / f"{uid}.json"
    payload = {
        "uid": uid,
        "user": username,
        "block_usb_storage": bool(rules.get("block_usb_storage") is True),
        "rules_hash": rules_hash,
    }
    tmp = state_dir / f".{uid}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _safe_chown(tmp, 0, gid)
    os.chmod(tmp, 0o640)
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

    # 2. kscreenlockerrc
    lock_rc = udir / "kscreenlockerrc"
    lock_changed = False
    auto_lock = rules.get("screen_lock_autolock")
    want_lock: str | None = None
    if auto_lock is True:
        try:
            l_min = max(1, min(480, int(rules.get("screen_lock_timeout_minutes") or 10)))
        except (TypeError, ValueError):
            l_min = 10
        want_lock = f"[Daemon]\nAutolock[$i]=true\nTimeout[$i]={l_min}\nLockOnResume[$i]=true\n"
    elif auto_lock is False or rules.get("kiosk_lock_screen") is True:
        want_lock = "[Daemon]\nAutolock[$i]=false\nLockOnResume[$i]=false\n"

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

    # 3. Hidden .desktop overlays + Contract v1 execution guards (*.core)
    apps_dir = udir / "share" / "applications"
    autostart_dir = udir / "autostart"

    def _toggle_desktop_hides(enabled: bool, filenames: tuple[str, ...], display_name: str, target_dir: Path) -> None:
        if enabled:
            (udir / "share").mkdir(parents=True, exist_ok=True)
            _safe_chown(udir / "share", 0, gid)
            os.chmod(udir / "share", 0o750)
            target_dir.mkdir(parents=True, exist_ok=True)
            _safe_chown(target_dir, 0, gid)
            os.chmod(target_dir, 0o750)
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

    _toggle_desktop_hides(block_term, TERMINAL_DESKTOPS, "Terminal", apps_dir)
    _toggle_desktop_hides(block_disc, DISCOVER_APPS, "Discover", apps_dir)
    _toggle_desktop_hides(block_disc, DISCOVER_AUTOSTART, "Discover", autostart_dir)
    _toggle_desktop_hides(block_ss, SYSSETTINGS_APPS, "System Settings", apps_dir)

    config.guards_base.mkdir(parents=True, exist_ok=True)
    os.chmod(config.guards_base, 0o755)
    guards_user_dir = config.guards_base / username
    _set_core_guard(guards_user_dir, "konsole", block_term, "Terminal access is disabled by Group Policy.", gid)
    _set_core_guard(guards_user_dir, "plasma-discover", block_disc, "Software Center is disabled by Group Policy.", gid)
    _set_core_guard(guards_user_dir, "systemsettings", block_ss, "System Settings is disabled by Group Policy.", gid)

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
                subprocess.run(
                    [
                        "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups",
                        "env", f"HOME={pw.pw_dir}", f"USER={username}", "LANG=C.UTF-8",
                        f"XDG_RUNTIME_DIR=/run/user/{uid}",
                        f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
                        f"XDG_DATA_DIRS={udir}/share:/usr/local/share:/usr/share",
                        f"XDG_CONFIG_DIRS={udir}:/etc/xdg",
                        "kbuildsycoca6", "--noincremental",
                    ],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
                )
        except Exception:
            pass

    return {
        "kdeglobals": kdeglobals.is_file(),
        "lock_changed": lock_changed,
        "block_terminal": block_term,
        "block_discover": block_disc,
        "block_systemsettings": block_ss,
    }
