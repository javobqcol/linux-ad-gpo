# SPDX-License-Identifier: GPL-3.0-or-later
"""System-level GPO rules (faillock, power/sleep, Bluetooth, scheduled poweroff, wallpapers)."""

from __future__ import annotations

import configparser
import hashlib
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .api_client import CoreApiClient
from .config import AgentConfig

SLEEP_TARGETS = ("sleep.target", "suspend.target", "hibernate.target", "hybrid-sleep.target")
ALLOWED_WP_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})


def apply_system_rules(rules: dict[str, Any]) -> str | None:
    """Apply machine-wide system/power rules; returns powerdevilrc text if disable_sleep=True."""
    # 1. PAM faillock
    if "disable_faillock" in rules and rules.get("disable_faillock") is not None:
        os.makedirs("/etc/security", exist_ok=True)
        if bool(rules.get("disable_faillock")):
            Path("/etc/security/faillock.conf").write_text("deny = 0\nfail_interval = 900\nunlock_time = 0\n", encoding="utf-8")
            subprocess.run(["faillock", "--reset"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            try:
                deny_n = max(1, min(50, int(rules.get("faillock_deny") or 5)))
            except (TypeError, ValueError):
                deny_n = 5
            try:
                unlock_s = max(0, min(86400, int(rules.get("faillock_unlock_time") if rules.get("faillock_unlock_time") is not None else 60)))
            except (TypeError, ValueError):
                unlock_s = 60
            Path("/etc/security/faillock.conf").write_text(f"deny = {deny_n}\nfail_interval = 900\nunlock_time = {unlock_s}\n", encoding="utf-8")

    # 2. Power / anti-sleep
    powerdevil_content: str | None = None
    if "disable_sleep" in rules and rules.get("disable_sleep") is not None:
        if bool(rules.get("disable_sleep")):
            try:
                screen_min = max(0, min(480, int(rules.get("screen_off_minutes") if rules.get("screen_off_minutes") is not None else 15)))
            except (TypeError, ValueError):
                screen_min = 15

            Path("/etc/systemd/sleep.conf.d").mkdir(parents=True, exist_ok=True)
            Path("/etc/systemd/sleep.conf.d/99-linux-ad-gpo-no-sleep.conf").write_text(
                "[Sleep]\nAllowSuspend=no\nAllowHibernation=no\nAllowHybridSleep=no\nAllowSuspendThenHibernate=no\n",
                encoding="utf-8",
            )
            Path("/etc/systemd/logind.conf.d").mkdir(parents=True, exist_ok=True)
            Path("/etc/systemd/logind.conf.d/98-linux-ad-gpo-power.conf").write_text(
                "[Login]\nIdleAction=ignore\nHandleSuspendKey=ignore\nHandleHibernateKey=ignore\n",
                encoding="utf-8",
            )
            subprocess.run(["systemctl", "mask", *SLEEP_TARGETS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

            if screen_min == 0:
                disp = "TurnOffDisplayWhenIdle=false\nDimDisplayWhenIdle=false\n"
            else:
                disp = f"TurnOffDisplayWhenIdle=true\nTurnOffDisplayIdleTimeoutSec={screen_min * 60}\nDimDisplayWhenIdle=false\n"
            powerdevil_content = (
                "[AC][SuspendAndShutdown]\nAutoSuspendAction=0\n\n"
                "[Battery][SuspendAndShutdown]\nAutoSuspendAction=0\n\n"
                "[LowBattery][SuspendAndShutdown]\nAutoSuspendAction=0\n\n"
                f"[AC][Display]\n{disp}\n[Battery][Display]\n{disp}\n[LowBattery][Display]\n{disp}"
            )
            Path("/etc/xdg").mkdir(parents=True, exist_ok=True)
            Path("/etc/xdg/powerdevilrc").write_text(powerdevil_content, encoding="utf-8")
        else:
            for p in (
                "/etc/systemd/sleep.conf.d/99-linux-ad-gpo-no-sleep.conf",
                "/etc/systemd/logind.conf.d/98-linux-ad-gpo-power.conf",
                "/etc/xdg/powerdevilrc",
            ):
                Path(p).unlink(missing_ok=True)
            subprocess.run(["systemctl", "unmask", *SLEEP_TARGETS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 3. TTY consoles
    tty_conf = Path("/etc/systemd/logind.conf.d/99-linux-ad-gpo-tty.conf")
    if rules.get("disable_tty") is True or rules.get("disable_chvt") is True:
        tty_conf.parent.mkdir(parents=True, exist_ok=True)
        tty_conf.write_text("[Login]\nNAutoVTs=0\n", encoding="utf-8")
    elif rules.get("disable_tty") is False:
        tty_conf.unlink(missing_ok=True)

    # 4. Bluetooth
    if "disable_bluetooth" in rules and rules.get("disable_bluetooth") is not None:
        bt_state = subprocess.run(["systemctl", "is-enabled", "bluetooth.service"], capture_output=True, text=True, check=False).stdout.strip()
        if bool(rules.get("disable_bluetooth")):
            subprocess.run(["rfkill", "block", "bluetooth"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if bt_state != "masked":
                subprocess.run(["systemctl", "mask", "--now", "bluetooth.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        elif bt_state == "masked":
            subprocess.run(["systemctl", "unmask", "bluetooth.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            subprocess.run(["rfkill", "unblock", "bluetooth"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            subprocess.run(["systemctl", "enable", "--now", "bluetooth.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 5. Scheduled daily poweroff
    sd_svc = Path("/etc/systemd/system/linux-ad-gpo-poweroff.service")
    sd_tmr = Path("/etc/systemd/system/linux-ad-gpo-poweroff.timer")
    if "scheduled_shutdown" in rules and rules.get("scheduled_shutdown") is not None:
        if bool(rules.get("scheduled_shutdown")):
            raw_t = str(rules.get("scheduled_shutdown_time") or "19:00").strip()
            m_t = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", raw_t)
            hhmm = f"{int(m_t.group(1)):02d}:{m_t.group(2)}" if m_t else "19:00"
            svc_txt = "[Unit]\nDescription=Scheduled daily poweroff (linux-ad-gpo)\n\n[Service]\nType=oneshot\nExecStart=/usr/bin/systemctl poweroff\n"
            tmr_txt = f"[Unit]\nDescription=Daily poweroff timer at {hhmm} (linux-ad-gpo)\n\n[Timer]\nOnCalendar=*-*-* {hhmm}:00\nPersistent=false\nAccuracySec=30s\n\n[Install]\nWantedBy=timers.target\n"
            changed = False
            if not sd_svc.is_file() or sd_svc.read_text(encoding="utf-8", errors="ignore") != svc_txt:
                sd_svc.write_text(svc_txt, encoding="utf-8")
                changed = True
            if not sd_tmr.is_file() or sd_tmr.read_text(encoding="utf-8", errors="ignore") != tmr_txt:
                sd_tmr.write_text(tmr_txt, encoding="utf-8")
                changed = True
            if changed:
                subprocess.run(["systemctl", "daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                subprocess.run(["systemctl", "enable", "--now", "linux-ad-gpo-poweroff.timer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        elif sd_tmr.exists() or sd_svc.exists():
            subprocess.run(["systemctl", "disable", "--now", "linux-ad-gpo-poweroff.timer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            sd_tmr.unlink(missing_ok=True)
            sd_svc.unlink(missing_ok=True)
            subprocess.run(["systemctl", "daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 6. Baloo & KWin
    if rules.get("disable_baloo") is True:
        Path("/etc/xdg").mkdir(parents=True, exist_ok=True)
        Path("/etc/xdg/baloofilerc").write_text("[Basic Settings]\nIndexing-Enabled=false\n", encoding="utf-8")
    if rules.get("kwin_low_effects") is True:
        Path("/etc/xdg").mkdir(parents=True, exist_ok=True)
        Path("/etc/xdg/kwinrc").write_text(
            "[Compositing]\nGLCore=true\nWindowsBlockCompositing=false\n\n"
            "[Plugins]\nblurEnabled=false\nkwin4_effect_translucencyEnabled=false\nslidingpopupsEnabled=false\n",
            encoding="utf-8",
        )

    return powerdevil_content


def download_cached_wallpaper(config: AgentConfig, client: CoreApiClient, rel_name: str, file_prefix: str) -> tuple[str, str]:
    fname = os.path.basename(str(rel_name or "").strip())
    ext = os.path.splitext(fname)[1].lower()
    if not fname or ext not in ALLOWED_WP_EXTS:
        return "", ""
    blob = client.download_wallpaper(fname)
    if not blob:
        return "", ""
    digest = hashlib.sha256(blob).hexdigest()
    bg_dir = Path(config.backgrounds_dir)
    bg_dir.mkdir(parents=True, exist_ok=True)
    dest = bg_dir / f"{file_prefix}-{digest[:12]}{ext}"
    if not dest.is_file():
        tmp = bg_dir / f".{dest.name}.{os.getpid()}.tmp"
        tmp.write_bytes(blob)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    for old_wp in bg_dir.glob(f"{file_prefix}-*"):
        if old_wp != dest and old_wp.is_file():
            old_wp.unlink(missing_ok=True)
    return str(dest), digest


SDDM_THEME_STYLES: frozenset[str] = frozenset({"dark", "light", "split"})


def apply_sddm_theme_style(theme_dir: str | Path, style: Any) -> bool:
    """Apply the machine GPO ``sddm_theme_style`` to the neutral linux-ad-gpo SDDM theme.

    Writes a ``theme.conf.user`` override (natively read by SDDM on top of ``theme.conf``)
    so the install-time default in ``theme.conf`` stays untouched. When the rule is not
    configured (missing / empty / unknown value) the override is removed and the greeter
    falls back to the deploy default. Does nothing if the theme is not installed.
    Returns True when the on-disk override changed (caller may restart the greeter).
    """
    tdir = Path(theme_dir)
    if not (tdir / "theme.conf").is_file():
        return False
    override = tdir / "theme.conf.user"
    norm = str(style or "").strip().lower()
    if norm not in SDDM_THEME_STYLES:
        if override.exists():
            override.unlink(missing_ok=True)
            return True
        return False
    content = f"# Managed by linux-ad-gpo (GPO sddm_theme_style). Do not edit.\n[General]\nthemeStyle={norm}\n"
    try:
        if override.is_file() and override.read_text(encoding="utf-8") == content:
            return False
    except OSError:
        pass
    tmp = override.with_name(f".{override.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, override)
    return True


def apply_lockscreen_wallpaper(rc_path: Path, wp_path: str, uid: int = 0, gid: int = 0) -> None:
    wp_uri = f"file://{wp_path}"
    rc_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = configparser.RawConfigParser()
    cfg.optionxform = str
    if rc_path.is_file():
        try:
            cfg.read(rc_path, encoding="utf-8")
        except Exception:
            pass
    sec_g, sec_w = "Greeter", "Greeter][Wallpaper][org.kde.image][General"
    for s in (sec_g, sec_w):
        if not cfg.has_section(s):
            cfg.add_section(s)
    if cfg.get(sec_g, "WallpaperPlugin", fallback="") == "org.kde.image" and cfg.get(sec_w, "Image", fallback="") == wp_uri:
        return
    cfg.set(sec_g, "WallpaperPlugin", "org.kde.image")
    cfg.set(sec_w, "Image", wp_uri)
    tmp = rc_path.with_name(f".{rc_path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        cfg.write(fh, space_around_delimiters=False)
    if os.geteuid() == 0:
        os.chown(tmp, uid, gid)
    os.chmod(tmp, 0o644 if uid == 0 else 0o600)
    os.replace(tmp, rc_path)


def _detect_user_gui_env(uid: int) -> dict[str, str]:
    extra: dict[str, str] = {}
    try:
        pids = subprocess.check_output(["pgrep", "-u", str(uid), "-f", "plasmashell|kwin_wayland"], text=True, stderr=subprocess.DEVNULL, timeout=3).split()
    except Exception:
        pids = []
    for pid in pids:
        ep = Path(f"/proc/{pid}/environ")
        if not ep.is_file():
            continue
        try:
            for item in ep.read_bytes().split(b"\x00"):
                if b"=" in item:
                    k, v = item.decode("utf-8", errors="ignore").split("=", 1)
                    if k in ("DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE"):
                        extra[k] = v
        except Exception:
            pass
    return extra


def apply_plasma_wallpaper(config: AgentConfig, uid: int, gid: int, username: str, uhome: str, wp_path: str, wp_hash: str) -> None:
    sig_file = Path(config.run_dir) / f"wp_applied_{uid}"
    cur_sig = f"{wp_path}:{wp_hash}"
    if sig_file.is_file() and sig_file.read_text(encoding="utf-8").strip() == cur_sig:
        return
    bus_path = f"/run/user/{uid}/bus"
    if not os.path.exists(bus_path):
        return
    gui = _detect_user_gui_env(uid)
    env_args = [
        f"USER={username}", f"LOGNAME={username}", f"HOME={uhome}",
        f"XDG_RUNTIME_DIR=/run/user/{uid}",
        f"DBUS_SESSION_BUS_ADDRESS={gui.get('DBUS_SESSION_BUS_ADDRESS', f'unix:path={bus_path}')}",
    ]
    for k in ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY"):
        if gui.get(k):
            env_args.append(f"{k}={gui[k]}")
    if not gui.get("WAYLAND_DISPLAY") and not gui.get("DISPLAY"):
        env_args.append("QT_QPA_PLATFORM=offscreen")

    base_cmd = ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "env", *env_args]
    res = subprocess.run([*base_cmd, "plasma-apply-wallpaperimage", wp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
    if res.returncode == 0:
        sig_file.parent.mkdir(parents=True, exist_ok=True)
        sig_file.write_text(cur_sig, encoding="utf-8")
        return

    wp_uri = f"file://{wp_path}"
    js = (
        'var ds = desktops(); for (var i = 0; i < ds.length; i++) {'
        ' var d = ds[i]; d.wallpaperPlugin = "org.kde.image";'
        ' d.currentConfigGroup = ["Wallpaper", "org.kde.image", "General"];'
        f' d.writeConfig("Image", "{wp_uri}"); }}'
    )
    res2 = subprocess.run(
        [*base_cmd, "busctl", "--user", "call", "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell", "evaluateScript", "s", js],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
    )
    if res2.returncode == 0:
        sig_file.parent.mkdir(parents=True, exist_ok=True)
        sig_file.write_text(cur_sig, encoding="utf-8")
