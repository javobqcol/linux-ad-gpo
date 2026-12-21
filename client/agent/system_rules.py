# SPDX-License-Identifier: GPL-3.0-or-later
"""System-level GPO rules (faillock, power/sleep, Bluetooth, scheduled poweroff, wallpapers)."""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .api_client import CoreApiClient
from .config import AgentConfig

SLEEP_TARGETS = ("sleep.target", "suspend.target", "hibernate.target", "hybrid-sleep.target")
TTY_UNITS = (
    "autovt@.service",
    "getty@tty2.service",
    "getty@tty3.service",
    "getty@tty4.service",
    "getty@tty5.service",
    "getty@tty6.service",
)
GPO_MANAGED_MARKER = "# Managed by linux-ad-gpo"
SUDO_GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")
SUDOERS_DROPIN_NAME = "50-linux-ad-gpo"
ALLOWED_WP_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
DESKTOP_CONTAINMENT_PLUGINS = frozenset({
    "org.kde.plasma.folder",
    "org.kde.desktopcontainment",
    "org.kde.plasma.desktop",
})
KIOSK_DESKTOP_LOCK_RULES = (
    "kiosk_unlocked_desktop",
    "kiosk_configure_locked",
    "kiosk_config_desktop",
)


def _write_file_if_changed(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8", errors="ignore") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def format_sudoers_group(group: str) -> str:
    """Normalize an AD group name for SSSD+sudoers (lowercase + space escaping)."""
    norm = str(group or "").strip().lower()
    if not norm or not SUDO_GROUP_RE.match(norm):
        return ""
    return "%" + norm.replace(" ", r"\ ")


def render_sudoers_dropin(sudo_groups: list[Any]) -> str:
    """Render deterministic /etc/sudoers.d/50-linux-ad-gpo content from Machine GPO rules."""
    entries: dict[str, tuple[str, bool]] = {}
    for item in sudo_groups:
        if isinstance(item, str):
            raw_grp, nopasswd = item.strip(), False
        elif isinstance(item, dict):
            raw_grp = str(item.get("group") or "").strip()
            nopasswd = bool(item.get("nopasswd", False))
        else:
            continue
        spec = format_sudoers_group(raw_grp)
        if not spec:
            continue
        entries[spec] = (spec, nopasswd)

    if not entries:
        return ""

    lines = [f"{GPO_MANAGED_MARKER} (sudo_groups) — do not edit manually"]
    for spec, nopasswd in entries.values():
        lines.append(f"Defaults:{spec} !targetpw")
        if nopasswd:
            lines.append(f"{spec} ALL=(ALL:ALL) NOPASSWD: ALL")
        else:
            lines.append(f"{spec} ALL=(ALL:ALL) ALL")
    return "\n".join(lines) + "\n"


def sync_sudo_groups(
    rules: dict[str, Any],
    *,
    etc_dir: str | Path = "/etc",
    visudo_bin: str | None = None,
) -> dict[str, Any]:
    """Apply or cleanly revert /etc/sudoers.d/50-linux-ad-gpo, strictly gated by `visudo -cf`."""
    sudoers_dir = Path(etc_dir) / "sudoers.d"
    target = sudoers_dir / SUDOERS_DROPIN_NAME
    enabled = rules.get("sudo_groups_enabled") is True and isinstance(rules.get("sudo_groups"), list)
    content = render_sudoers_dropin(rules.get("sudo_groups") or []) if enabled else ""

    if not content:
        if target.exists():
            target.unlink(missing_ok=True)
            return {"active": False, "changed": True, "validated": True}
        return {"active": False, "changed": False, "validated": True}

    if target.is_file():
        try:
            cur_mode = target.stat().st_mode & 0o777
            if cur_mode == 0o440 and target.read_text(encoding="utf-8", errors="ignore") == content:
                return {"active": True, "changed": False, "validated": True}
        except OSError:
            pass

    visudo = visudo_bin or shutil.which("visudo") or ("/usr/sbin/visudo" if os.path.isfile("/usr/sbin/visudo") else "")
    if not visudo:
        return {"active": False, "changed": False, "validated": False, "error": "visudo not found"}

    sudoers_dir.mkdir(parents=True, exist_ok=True)
    tmp = sudoers_dir / f".{SUDOERS_DROPIN_NAME}.{os.getpid()}.tmp"
    try:
        tmp.write_text(content, encoding="utf-8")
        if os.geteuid() == 0:
            os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o440)
        check = subprocess.run([visudo, "-cf", str(tmp)], capture_output=True, text=True, timeout=5, check=False)
        if check.returncode != 0:
            tmp.unlink(missing_ok=True)
            return {
                "active": False,
                "changed": False,
                "validated": False,
                "error": (check.stderr or check.stdout or f"visudo failed (exit {check.returncode})").strip(),
            }
        os.replace(tmp, target)
        return {"active": True, "changed": True, "validated": True}
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        return {"active": False, "changed": False, "validated": False, "error": str(exc)}


def apply_system_rules(rules: dict[str, Any], *, etc_dir: str | Path = "/etc") -> dict[str, Any]:
    """Apply machine-wide system/power rules live (zero reboot required, R-15).

    Returns a summary dict consumed by ``apply_user_system_rules_live()`` to reload
    active user services (PowerDevil, KWin, Baloo) when settings change.
    """
    etc = Path(etc_dir)

    # 1. PAM faillock
    if "disable_faillock" in rules and rules.get("disable_faillock") is not None:
        if bool(rules.get("disable_faillock")):
            if _write_file_if_changed(etc / "security" / "faillock.conf", "deny = 0\nfail_interval = 900\nunlock_time = 0\n"):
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
            _write_file_if_changed(etc / "security" / "faillock.conf", f"deny = {deny_n}\nfail_interval = 900\nunlock_time = {unlock_s}\n")

    # 2. Power / anti-sleep
    powerdevil_content: str | None = None
    disable_sleep_state: bool | None = None
    if "disable_sleep" in rules and rules.get("disable_sleep") is not None:
        disable_sleep_state = bool(rules.get("disable_sleep"))
        sleep_conf = etc / "systemd" / "sleep.conf.d" / "99-linux-ad-gpo-no-sleep.conf"
        logind_pwr = etc / "systemd" / "logind.conf.d" / "98-linux-ad-gpo-power.conf"
        xdg_pd = etc / "xdg" / "powerdevilrc"
        if disable_sleep_state:
            try:
                screen_min = max(0, min(480, int(rules.get("screen_off_minutes") if rules.get("screen_off_minutes") is not None else 15)))
            except (TypeError, ValueError):
                screen_min = 15

            c1 = _write_file_if_changed(
                sleep_conf,
                "[Sleep]\nAllowSuspend=no\nAllowHibernation=no\nAllowHybridSleep=no\nAllowSuspendThenHibernate=no\n",
            )
            c2 = _write_file_if_changed(
                logind_pwr,
                "[Login]\nIdleAction=ignore\nHandleSuspendKey=ignore\nHandleHibernateKey=ignore\n",
            )
            if c1 or c2:
                subprocess.run(["systemctl", "mask", *SLEEP_TARGETS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

            if screen_min == 0:
                disp = "TurnOffDisplayWhenIdle=false\nDimDisplayWhenIdle=false\n"
            else:
                disp = f"TurnOffDisplayWhenIdle=true\nTurnOffDisplayIdleTimeoutSec={screen_min * 60}\nDimDisplayWhenIdle=false\n"
            powerdevil_content = (
                f"{GPO_MANAGED_MARKER} (disable_sleep)\n"
                "[AC][SuspendAndShutdown]\nAutoSuspendAction=0\n\n"
                "[Battery][SuspendAndShutdown]\nAutoSuspendAction=0\n\n"
                "[LowBattery][SuspendAndShutdown]\nAutoSuspendAction=0\n\n"
                f"[AC][Display]\n{disp}\n[Battery][Display]\n{disp}\n[LowBattery][Display]\n{disp}"
            )
            _write_file_if_changed(xdg_pd, powerdevil_content)
        else:
            had_any = any(p.exists() for p in (sleep_conf, logind_pwr, xdg_pd))
            for p in (sleep_conf, logind_pwr, xdg_pd):
                p.unlink(missing_ok=True)
            if had_any:
                subprocess.run(["systemctl", "unmask", *SLEEP_TARGETS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 3. TTY consoles (R-15: mask/stop getty@tty2..6 & autovt@ live so no full reboot is required)
    tty_conf = etc / "systemd" / "logind.conf.d" / "99-linux-ad-gpo-tty.conf"
    if rules.get("disable_tty") is True or rules.get("disable_chvt") is True:
        if _write_file_if_changed(tty_conf, "[Login]\nNAutoVTs=0\n"):
            subprocess.run(["systemctl", "mask", "--now", *TTY_UNITS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    elif rules.get("disable_tty") is False:
        if tty_conf.exists():
            tty_conf.unlink(missing_ok=True)
            subprocess.run(["systemctl", "unmask", *TTY_UNITS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 4. Bluetooth
    if "disable_bluetooth" in rules and rules.get("disable_bluetooth") is not None:
        bt_state = subprocess.run(["systemctl", "is-enabled", "bluetooth.service"], capture_output=True, text=True, check=False).stdout.strip()
        rfkill_bin = shutil.which("rfkill") or ("/usr/sbin/rfkill" if os.path.isfile("/usr/sbin/rfkill") else None)
        if bool(rules.get("disable_bluetooth")):
            if rfkill_bin:
                subprocess.run([rfkill_bin, "block", "bluetooth"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if bt_state != "masked":
                subprocess.run(["systemctl", "mask", "--now", "bluetooth.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        elif bt_state == "masked":
            subprocess.run(["systemctl", "unmask", "bluetooth.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if rfkill_bin:
                subprocess.run([rfkill_bin, "unblock", "bluetooth"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            subprocess.run(["systemctl", "enable", "--now", "bluetooth.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 5. Scheduled daily poweroff
    sd_svc = etc / "systemd" / "system" / "linux-ad-gpo-poweroff.service"
    sd_tmr = etc / "systemd" / "system" / "linux-ad-gpo-poweroff.timer"
    if "scheduled_shutdown" in rules and rules.get("scheduled_shutdown") is not None:
        if bool(rules.get("scheduled_shutdown")):
            raw_t = str(rules.get("scheduled_shutdown_time") or "19:00").strip()
            m_t = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", raw_t)
            hhmm = f"{int(m_t.group(1)):02d}:{m_t.group(2)}" if m_t else "19:00"
            svc_txt = "[Unit]\nDescription=Scheduled daily poweroff (linux-ad-gpo)\n\n[Service]\nType=oneshot\nExecStart=/usr/bin/systemctl poweroff\n"
            tmr_txt = f"[Unit]\nDescription=Daily poweroff timer at {hhmm} (linux-ad-gpo)\n\n[Timer]\nOnCalendar=*-*-* {hhmm}:00\nPersistent=false\nAccuracySec=30s\n\n[Install]\nWantedBy=timers.target\n"
            changed = _write_file_if_changed(sd_svc, svc_txt) or _write_file_if_changed(sd_tmr, tmr_txt)
            if changed:
                subprocess.run(["systemctl", "daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                subprocess.run(["systemctl", "enable", "--now", "linux-ad-gpo-poweroff.timer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        elif sd_tmr.exists() or sd_svc.exists():
            subprocess.run(["systemctl", "disable", "--now", "linux-ad-gpo-poweroff.timer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            sd_tmr.unlink(missing_ok=True)
            sd_svc.unlink(missing_ok=True)
            subprocess.run(["systemctl", "daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 6. Baloo & KWin (R-15: clean revert on False + change flag for live D-Bus reconfigure)
    baloo_rc = etc / "xdg" / "baloofilerc"
    baloo_state: bool | None = None
    if rules.get("disable_baloo") is True:
        baloo_state = True
        _write_file_if_changed(baloo_rc, f"{GPO_MANAGED_MARKER} (disable_baloo)\n[Basic Settings]\nIndexing-Enabled=false\n")
    elif rules.get("disable_baloo") is False:
        baloo_state = False
        baloo_rc.unlink(missing_ok=True)

    kwin_rc = etc / "xdg" / "kwinrc"
    kwin_changed = False
    if rules.get("kwin_low_effects") is True:
        kwin_txt = (
            f"{GPO_MANAGED_MARKER} (kwin_low_effects)\n"
            "[Compositing]\nGLCore=true\nWindowsBlockCompositing=false\n\n"
            "[Plugins]\nblurEnabled=false\nkwin4_effect_translucencyEnabled=false\nslidingpopupsEnabled=false\n"
        )
        kwin_changed = _write_file_if_changed(kwin_rc, kwin_txt)
    elif rules.get("kwin_low_effects") is False and kwin_rc.is_file():
        txt = kwin_rc.read_text(encoding="utf-8", errors="ignore")
        if GPO_MANAGED_MARKER in txt or "kwin4_effect_translucencyEnabled=false" in txt:
            kwin_rc.unlink(missing_ok=True)
            kwin_changed = True

    # 7. Declarative AD sudo groups (/etc/sudoers.d/50-linux-ad-gpo validated with visudo -cf)
    sudo_result = sync_sudo_groups(rules, etc_dir=etc)

    # 8. Local Samba usershares + optional WS-Discovery (wsdd2 / wsdd)
    usershares_result = sync_local_usershares(rules, etc_dir=etc)

    return {
        "powerdevil_content": powerdevil_content,
        "disable_sleep": disable_sleep_state,
        "baloo_state": baloo_state,
        "kwin_changed": kwin_changed,
        "sudo_groups": sudo_result,
        "usershares": usershares_result,
    }


def _first_existing_unit(candidates: tuple[str, ...]) -> str:
    """Return the first systemd unit name that exists on this host, or ''."""
    for unit in candidates:
        res = subprocess.run(
            ["systemctl", "cat", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode == 0:
            return unit
    return ""


def sync_local_usershares(
    rules: dict[str, Any],
    *,
    etc_dir: str | Path = "/etc",
    lib_dir: str | Path = "/var/lib/samba",
    run_systemctl: bool = True,
) -> dict[str, Any]:
    """Manage local Samba usershares + optional WS-Discovery (wsdd2/wsdd) cleanly."""
    if "allow_local_usershares" not in rules or rules.get("allow_local_usershares") is None:
        return {"active": None, "changed": False}

    enabled = bool(rules.get("allow_local_usershares"))
    samba_etc = Path(etc_dir) / "samba"
    conf_path = samba_etc / "usershares.conf"
    smb_conf = samba_etc / "smb.conf"
    shares_dir = Path(lib_dir) / "usershares"
    include_line = f"include = {conf_path}"
    changed = False

    if enabled:
        shares_dir.mkdir(parents=True, exist_ok=True)
        group_name = str(rules.get("usershares_group") or "sambashare").strip() or "sambashare"
        try:
            os.chmod(shares_dir, 0o1770)
            if os.geteuid() == 0:
                import grp
                try:
                    gid = grp.getgrnam(group_name).gr_gid
                    os.chown(shares_dir, 0, gid)
                except KeyError:
                    pass
        except OSError:
            pass

        snippet = (
            f"{GPO_MANAGED_MARKER} (allow_local_usershares) — do not edit manually\n"
            f"   usershare path = {shares_dir}\n"
            "   usershare max shares = 50\n"
            "   usershare allow guests = no\n"
            "   usershare owner only = yes\n"
        )
        changed = _write_file_if_changed(conf_path, snippet) or changed
        if smb_conf.is_file():
            raw = smb_conf.read_text(encoding="utf-8", errors="ignore")
            if include_line not in raw and "[global]" in raw:
                updated = raw.replace("[global]", f"[global]\n   {include_line}", 1)
                smb_conf.write_text(updated, encoding="utf-8")
                changed = True

        if run_systemctl:
            smb_unit = _first_existing_unit(("smb.service", "smbd.service"))
            if smb_unit:
                subprocess.run(["systemctl", "enable", "--now", smb_unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            wsd_unit = _first_existing_unit(("wsdd2.service", "wsdd.service"))
            if wsd_unit:
                subprocess.run(["systemctl", "enable", "--now", wsd_unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return {"active": True, "changed": changed}

    # Disabled: remove managed usershares drop-in and stop Samba/WS-Discovery
    if conf_path.is_file():
        txt = conf_path.read_text(encoding="utf-8", errors="ignore")
        if GPO_MANAGED_MARKER in txt:
            conf_path.unlink(missing_ok=True)
            changed = True
    if run_systemctl:
        for unit in ("wsdd2.service", "wsdd.service", "smb.service", "smbd.service"):
            if _first_existing_unit((unit,)):
                subprocess.run(["systemctl", "disable", "--now", unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return {"active": False, "changed": changed}


def apply_user_system_rules_live(
    config: AgentConfig,
    *,
    uid: int,
    gid: int,
    username: str,
    uhome: str,
    sys_result: dict[str, Any],
) -> dict[str, bool]:
    """Propagate machine power/Baloo/KWin changes live into the active Plasma 6 user session (R-15)."""
    reloaded = {"powerdevil": False, "baloo": False, "kwin": False}
    if uid < 1000 or not os.path.isdir(uhome):
        return reloaded

    has_bus = os.path.exists(f"/run/user/{uid}/bus")
    base_cmd = _build_user_gui_cmd(uid, gid, username, uhome) if has_bus else []
    run_dir = Path(config.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    # 1. PowerDevil (disable_sleep)
    pd_content = sys_result.get("powerdevil_content")
    disable_sleep = sys_result.get("disable_sleep")
    pdp = Path(uhome) / ".config" / "powerdevilrc"
    pd_changed = False
    if pd_content is not None:
        pdp.parent.mkdir(parents=True, exist_ok=True)
        if not pdp.is_file() or pdp.read_text(encoding="utf-8", errors="ignore") != pd_content:
            pdp.write_text(pd_content, encoding="utf-8")
            if os.geteuid() == 0:
                os.chown(pdp, uid, gid)
            pd_changed = True
    elif disable_sleep is False and pdp.is_file():
        txt = pdp.read_text(encoding="utf-8", errors="ignore")
        if GPO_MANAGED_MARKER in txt or "AutoSuspendAction=0" in txt:
            pdp.unlink(missing_ok=True)
            pd_changed = True

    if pd_changed and has_bus:
        subprocess.run(
            [*base_cmd, "systemctl", "--user", "try-restart", "plasma-powerdevil.service"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
        )
        reloaded["powerdevil"] = True

    # 2. Baloo (disable_baloo)
    baloo_state = sys_result.get("baloo_state")
    baloo_marker = run_dir / f"baloo_state_{uid}"
    cur_baloo_marker = baloo_marker.read_text(encoding="utf-8", errors="ignore").strip() if baloo_marker.is_file() else ""
    if baloo_state is True and cur_baloo_marker != "disabled":
        bp = Path(uhome) / ".config" / "baloofilerc"
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(f"{GPO_MANAGED_MARKER} (disable_baloo)\n[Basic Settings]\nIndexing-Enabled=false\n", encoding="utf-8")
        if os.geteuid() == 0:
            os.chown(bp, uid, gid)
        if has_bus:
            r = subprocess.run(
                [*base_cmd, "balooctl6", "disable"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
            )
            if r.returncode != 0:
                subprocess.run(["pkill", "-u", str(uid), "-x", "baloo_file"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            subprocess.run(["pkill", "-u", str(uid), "-x", "baloo_file"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        baloo_marker.write_text("disabled\n", encoding="utf-8")
        reloaded["baloo"] = True
    elif baloo_state is False and cur_baloo_marker != "enabled":
        bp = Path(uhome) / ".config" / "baloofilerc"
        if bp.is_file() and (GPO_MANAGED_MARKER in bp.read_text(encoding="utf-8", errors="ignore") or cur_baloo_marker == "disabled"):
            bp.unlink(missing_ok=True)
        if has_bus:
            subprocess.run(
                [*base_cmd, "balooctl6", "enable"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
            )
        baloo_marker.write_text("enabled\n", encoding="utf-8")
        reloaded["baloo"] = True

    # 3. KWin live reconfigure (kwin_low_effects)
    if sys_result.get("kwin_changed") and has_bus:
        subprocess.run(
            [*base_cmd, "busctl", "--user", "call", "org.kde.KWin", "/KWin", "org.kde.KWin", "reconfigure"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, check=False,
        )
        reloaded["kwin"] = True

    return reloaded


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
WALLPAPER_FIT_MODES: frozenset[str] = frozenset({"fill", "fit", "center", "stretch"})
# Neutral dark background fill behind Fit/Center wallpapers (matches SDDM dark theme, avoids Plasma's #ffffff default).
DEFAULT_WALLPAPER_BG_COLOR: str = "#0f172a"
# Official Qt6 QQuickImage::FillMode integers supported by KDE Plasma 6.6+ org.kde.image
# (verified against /usr/share/plasma/wallpapers/org.kde.image/contents/ui/config.qml).
PLASMA_FILL_MODE_MAP: dict[str, int] = {
    "stretch": 0,  # Image.Stretch
    "fit": 1,      # Image.PreserveAspectFit
    "fill": 2,     # Image.PreserveAspectCrop (Plasma default)
    "center": 6,   # Image.Pad
}


def normalize_wallpaper_fit(fit_mode: Any) -> str:
    """Return canonical fit mode ('fill'|'fit'|'center'|'stretch'), or '' if unset/invalid."""
    norm = str(fit_mode or "").strip().lower()
    return norm if norm in WALLPAPER_FIT_MODES else ""


def resolve_plasma_fill_mode(fit_mode: Any) -> int:
    """Map portable wallpaper fit mode to KDE Plasma 6 org.kde.image FillMode integer (default 2=fill)."""
    norm = normalize_wallpaper_fit(fit_mode) or "fill"
    return PLASMA_FILL_MODE_MAP[norm]


def apply_sddm_theme_style(theme_dir: str | Path, style: Any, *, bg_fit: Any = None) -> bool:
    """Apply machine GPO ``sddm_theme_style`` and ``sddm_login_wallpaper_fit`` to SDDM theme.conf.user.

    Writes a ``theme.conf.user`` override (natively read by SDDM on top of ``theme.conf``)
    so the install-time default in ``theme.conf`` stays untouched. When neither setting is
    configured, removes ``theme.conf.user`` so the greeter falls back to deploy defaults.
    Returns True when the on-disk override changed (caller may restart the greeter).
    """
    tdir = Path(theme_dir)
    if not (tdir / "theme.conf").is_file():
        return False
    override = tdir / "theme.conf.user"
    norm_style = str(style or "").strip().lower()
    if norm_style not in SDDM_THEME_STYLES:
        norm_style = ""
    norm_fit = normalize_wallpaper_fit(bg_fit)
    if not norm_style and not norm_fit:
        if override.exists():
            override.unlink(missing_ok=True)
            return True
        return False
    lines = ["# Managed by linux-ad-gpo (GPO SDDM overrides). Do not edit.", "[General]"]
    if norm_style:
        lines.append(f"themeStyle={norm_style}")
    if norm_fit:
        lines.append(f"backgroundFillMode={norm_fit}")
    content = "\n".join(lines) + "\n"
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


def cleanup_cached_wallpapers(backgrounds_dir: str | Path, file_prefix: str) -> int:
    """Remove cached GPO wallpapers matching ``<file_prefix>-*`` and return removed count."""
    bg_dir = Path(backgrounds_dir)
    if not bg_dir.is_dir():
        return 0
    removed = 0
    for old_wp in bg_dir.glob(f"{file_prefix}-*"):
        if old_wp.is_file():
            try:
                old_wp.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def sync_sddm_wallpaper(
    backgrounds_dir: str | Path,
    *,
    enabled: bool,
    wp_local: str = "",
    wp_hash: str = "",
) -> bool:
    """Apply or revert SDDM login wallpaper without tattooing (R-04).

    When ``enabled`` is True and ``wp_local`` exists, backs up any pre-existing non-GPO
    ``sddm-login.jpg`` once to ``.sddm-login-default.jpg`` and installs the GPO image.
    When ``enabled`` is False (disabled, not configured, or unlinked), restores
    ``.sddm-login-default.jpg`` if present or removes the GPO-installed ``sddm-login.jpg``
    so the SDDM theme falls back to its built-in gradient.
    Returns True if ``sddm-login.jpg`` changed on disk.
    """
    bg_dir = Path(backgrounds_dir)
    bg_dir.mkdir(parents=True, exist_ok=True)
    sddm_dest = bg_dir / "sddm-login.jpg"
    sddm_def = bg_dir / ".sddm-login-default.jpg"
    sddm_marker = bg_dir / ".sddm-login-gpo.sha256"

    if enabled and wp_local and Path(wp_local).is_file():
        src_bytes = Path(wp_local).read_bytes()
        target_hash = wp_hash or hashlib.sha256(src_bytes).hexdigest()
        # Preserve any pre-existing non-GPO sddm-login.jpg before first overwrite
        if sddm_dest.is_file() and not sddm_def.is_file() and not sddm_marker.is_file():
            tmp_def = bg_dir / f".sddm-login-default.{os.getpid()}.tmp"
            tmp_def.write_bytes(sddm_dest.read_bytes())
            os.chmod(tmp_def, 0o644)
            os.replace(tmp_def, sddm_def)
        cur_h = hashlib.sha256(sddm_dest.read_bytes()).hexdigest() if sddm_dest.is_file() else ""
        if cur_h != target_hash:
            tmp_s = sddm_dest.with_name(f".sddm-login.{os.getpid()}.tmp")
            tmp_s.write_bytes(src_bytes)
            os.chmod(tmp_s, 0o644)
            os.replace(tmp_s, sddm_dest)
            sddm_marker.write_text(target_hash + "\n", encoding="utf-8")
            os.chmod(sddm_marker, 0o644)
            return True
        if not sddm_marker.is_file():
            sddm_marker.write_text(target_hash + "\n", encoding="utf-8")
            os.chmod(sddm_marker, 0o644)
        return False

    # Disabled / not configured / GPO unlinked -> revert cleanly
    removed_cache = cleanup_cached_wallpapers(bg_dir, "gpo-sddm")
    had_gpo = sddm_marker.is_file() or removed_cache > 0
    sddm_marker.unlink(missing_ok=True)

    if sddm_def.is_file():
        def_b = sddm_def.read_bytes()
        if not sddm_dest.is_file() or sddm_dest.read_bytes() != def_b:
            tmp_r = sddm_dest.with_name(f".sddm-login.{os.getpid()}.tmp")
            tmp_r.write_bytes(def_b)
            os.chmod(tmp_r, 0o644)
            os.replace(tmp_r, sddm_dest)
            return True
        return False

    if sddm_dest.is_file() and had_gpo:
        sddm_dest.unlink(missing_ok=True)
        return True
    return False


def clear_legacy_lockscreen_wallpaper(rc_path: Path, uid: int = 0, gid: int = 0) -> bool:
    """Remove legacy GPO lockscreen wallpaper entries previously tattooed into kscreenlockerrc."""
    if not rc_path.is_file():
        return False
    cfg = configparser.RawConfigParser()
    cfg.optionxform = str
    try:
        cfg.read(rc_path, encoding="utf-8")
    except Exception:
        return False

    sec_g, sec_w = "Greeter", "Greeter][Wallpaper][org.kde.image][General"
    img = cfg.get(sec_w, "Image", fallback="") if cfg.has_section(sec_w) else ""
    if "gpo-lockscreen-" not in img:
        return False

    cfg.remove_option(sec_w, "Image")
    if not cfg.options(sec_w):
        cfg.remove_section(sec_w)
    if cfg.has_section(sec_g) and cfg.get(sec_g, "WallpaperPlugin", fallback="") == "org.kde.image":
        cfg.remove_option(sec_g, "WallpaperPlugin")
        if not cfg.options(sec_g):
            cfg.remove_section(sec_g)

    if not cfg.sections():
        rc_path.unlink(missing_ok=True)
        return True

    tmp = rc_path.with_name(f".{rc_path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        cfg.write(fh, space_around_delimiters=False)
    if os.geteuid() == 0:
        try:
            os.chown(tmp, uid, gid)
        except OSError:
            pass
    os.chmod(tmp, 0o644 if uid == 0 else 0o600)
    os.replace(tmp, rc_path)
    return True


def _find_desktop_containment_ids(lines: list[str]) -> list[str]:
    desktop_ids: list[str] = []
    cur_sec = ""
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            cur_sec = s
            continue
        m = re.match(r"^\[Containments\]\[(\d+)\]$", cur_sec)
        if m and s.startswith("plugin="):
            plug = s.split("=", 1)[1].strip()
            if plug in DESKTOP_CONTAINMENT_PLUGINS:
                cid = m.group(1)
                if cid not in desktop_ids:
                    desktop_ids.append(cid)
    return desktop_ids


def snapshot_appletsrc_wallpapers(appletsrc_path: str | Path) -> dict[str, dict[str, str | None]]:
    """Capture original per-containment wallpaper plugin and image before GPO overwrites them."""
    p = Path(appletsrc_path)
    if not p.is_file():
        return {}
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    desktop_ids = _find_desktop_containment_ids(lines)
    if not desktop_ids:
        return {}

    snap: dict[str, dict[str, str | None]] = {
        cid: {"wallpaper_plugin": None, "image": None, "fill_mode": None, "color": None} for cid in desktop_ids
    }
    cont_sec_map = {f"[Containments][{cid}]": cid for cid in desktop_ids}
    wp_sec_map = {f"[Containments][{cid}][Wallpaper][org.kde.image][General]": cid for cid in desktop_ids}

    cur_sec = ""
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            cur_sec = s
            continue
        if cur_sec in cont_sec_map and "=" in s:
            k, v = s.split("=", 1)
            if k.strip().lower() == "wallpaperplugin":
                snap[cont_sec_map[cur_sec]]["wallpaper_plugin"] = v.strip()
        elif cur_sec in wp_sec_map and s.startswith("Image="):
            val = s.split("=", 1)[1].strip()
            # Never snapshot an already-tattooed GPO wallpaper as the user's original
            snap[wp_sec_map[cur_sec]]["image"] = None if "gpo-desktop-" in val else val
        elif cur_sec in wp_sec_map and s.startswith("FillMode="):
            snap[wp_sec_map[cur_sec]]["fill_mode"] = s.split("=", 1)[1].strip()
        elif cur_sec in wp_sec_map and s.startswith("Color="):
            snap[wp_sec_map[cur_sec]]["color"] = s.split("=", 1)[1].strip()
    return snap


def _appletsrc_has_gpo_wallpaper(appletsrc_path: str | Path) -> bool:
    p = Path(appletsrc_path)
    if not p.is_file():
        return False
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s.startswith("Image=") and "gpo-desktop-" in s:
                return True
    except OSError:
        pass
    return False


def update_appletsrc_wallpaper(
    appletsrc_path: str | Path,
    wp_uri: str | None,
    uid: int,
    gid: int,
    *,
    fill_mode: int | None = None,
    bg_color: str | None = None,
    restore_map: dict[str, dict[str, str | None]] | None = None,
) -> bool:
    """Set or restore desktop containment wallpapers directly in plasma-org.kde.plasma.desktop-appletsrc.

    When ``wp_uri`` is a non-empty string, sets ``org.kde.image`` + ``Image=<wp_uri>`` (and
    optional ``FillMode=<int>`` / ``Color=<hex>``) on all desktop containments (works even when
    Kiosk locks reject D-Bus evaluateScript, R-16). When ``wp_uri`` is None, restores each
    containment from ``restore_map`` (removing ``Image=``, ``FillMode=``, and ``Color=`` so
    Plasma reverts to defaults, R-04).
    Returns True if the file was modified.
    """
    p = Path(appletsrc_path)
    if not p.is_file():
        return False
    orig_text = p.read_text(encoding="utf-8", errors="replace")
    lines = orig_text.splitlines()
    desktop_ids = _find_desktop_containment_ids(lines)
    if not desktop_ids:
        return False

    cont_sec_map = {f"[Containments][{cid}]": cid for cid in desktop_ids}
    wp_sec_map = {f"[Containments][{cid}][Wallpaper][org.kde.image][General]": cid for cid in desktop_ids}

    def _target_image(cid: str) -> str | None:
        if wp_uri:
            return wp_uri
        info = (restore_map or {}).get(cid) or {}
        val = info.get("image")
        return str(val) if val else None

    def _target_fill(cid: str) -> str | None:
        if wp_uri:
            return str(fill_mode) if fill_mode is not None else None
        info = (restore_map or {}).get(cid) or {}
        val = info.get("fill_mode")
        return str(val) if val is not None and str(val) != "" else None

    def _target_color(cid: str) -> str | None:
        if wp_uri:
            return str(bg_color) if bg_color else None
        info = (restore_map or {}).get(cid) or {}
        val = info.get("color")
        return str(val) if val else None

    def _target_plugin(cid: str) -> str | None:
        if wp_uri:
            return "org.kde.image"
        info = (restore_map or {}).get(cid) or {}
        val = info.get("wallpaper_plugin")
        return str(val) if val else None

    seen_wp_sec: set[str] = set()
    seen_wp_img: set[str] = set()
    seen_wp_fill: set[str] = set()
    seen_wp_color: set[str] = set()
    seen_cont_plug: set[str] = set()
    out: list[str] = []
    cur_sec = ""

    def _flush_section_defaults(sec: str) -> None:
        if sec in wp_sec_map:
            if sec not in seen_wp_img:
                tgt_img = _target_image(wp_sec_map[sec])
                if tgt_img:
                    out.append(f"Image={tgt_img}")
                seen_wp_img.add(sec)
            if sec not in seen_wp_fill:
                tgt_fill = _target_fill(wp_sec_map[sec])
                if tgt_fill is not None:
                    out.append(f"FillMode={tgt_fill}")
                seen_wp_fill.add(sec)
            if sec not in seen_wp_color:
                tgt_col = _target_color(wp_sec_map[sec])
                if tgt_col:
                    out.append(f"Color={tgt_col}")
                seen_wp_color.add(sec)
        if sec in cont_sec_map and sec not in seen_cont_plug:
            tgt_plug = _target_plugin(cont_sec_map[sec])
            if tgt_plug:
                out.append(f"wallpaperplugin={tgt_plug}")
            seen_cont_plug.add(sec)

    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            _flush_section_defaults(cur_sec)
            cur_sec = s
            if cur_sec in wp_sec_map:
                seen_wp_sec.add(cur_sec)
            out.append(line)
            continue

        if cur_sec in wp_sec_map and s.startswith("Image="):
            tgt_img = _target_image(wp_sec_map[cur_sec])
            if tgt_img:
                out.append(f"Image={tgt_img}")
            seen_wp_img.add(cur_sec)
            continue

        if cur_sec in wp_sec_map and s.startswith("FillMode="):
            tgt_fill = _target_fill(wp_sec_map[cur_sec])
            if tgt_fill is not None:
                out.append(f"FillMode={tgt_fill}")
            seen_wp_fill.add(cur_sec)
            continue

        if cur_sec in wp_sec_map and s.startswith("Color="):
            tgt_col = _target_color(wp_sec_map[cur_sec])
            if tgt_col:
                out.append(f"Color={tgt_col}")
            seen_wp_color.add(cur_sec)
            continue

        if cur_sec in cont_sec_map and "=" in s:
            key_raw = s.split("=", 1)[0].strip()
            if key_raw.lower() == "wallpaperplugin":
                tgt_plug = _target_plugin(cont_sec_map[cur_sec])
                if tgt_plug:
                    out.append(f"{key_raw}={tgt_plug}")
                else:
                    out.append(line)
                seen_cont_plug.add(cur_sec)
                continue

        out.append(line)

    _flush_section_defaults(cur_sec)

    for sec_hdr, cid in wp_sec_map.items():
        if sec_hdr not in seen_wp_sec:
            tgt_img = _target_image(cid)
            tgt_fill = _target_fill(cid)
            tgt_col = _target_color(cid)
            if tgt_img or tgt_fill is not None or tgt_col:
                out.append("")
                out.append(sec_hdr)
                if tgt_img:
                    out.append(f"Image={tgt_img}")
                if tgt_fill is not None:
                    out.append(f"FillMode={tgt_fill}")
                if tgt_col:
                    out.append(f"Color={tgt_col}")

    new_text = "\n".join(out) + "\n"
    if new_text == orig_text:
        return False

    tmp = p.parent / f".{p.name}.{os.getpid()}.tmp"
    tmp.write_text(new_text, encoding="utf-8")
    if os.geteuid() == 0:
        try:
            os.chown(tmp, uid, gid)
        except OSError:
            pass
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return True


def _build_user_gui_cmd(uid: int, gid: int, username: str, uhome: str) -> list[str]:
    bus_path = f"/run/user/{uid}/bus"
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
    return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "env", *env_args]


def apply_plasma_wallpaper(
    config: AgentConfig,
    uid: int,
    gid: int,
    username: str,
    uhome: str,
    wp_path: str,
    wp_hash: str,
    *,
    kiosk_locked: bool = False,
    fit_mode: Any = None,
) -> bool:
    fit_norm = normalize_wallpaper_fit(fit_mode) or "fill"
    fill_int = resolve_plasma_fill_mode(fit_norm)
    sig_file = Path(config.run_dir) / f"wp_applied_{uid}"
    cur_sig = f"set:{wp_path}:{wp_hash}:{fit_norm}:{DEFAULT_WALLPAPER_BG_COLOR}"
    if sig_file.is_file() and sig_file.read_text(encoding="utf-8").strip() == cur_sig:
        return False
    bus_path = f"/run/user/{uid}/bus"
    if not os.path.exists(bus_path):
        return False

    appletsrc = Path(uhome) / ".config" / "plasma-org.kde.plasma.desktop-appletsrc"
    backup_file = Path(config.cache_dir) / f"desktop-wp-orig-{uid}.json"
    if not backup_file.is_file() and appletsrc.is_file():
        snap = snapshot_appletsrc_wallpapers(appletsrc)
        if snap:
            backup_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_b = backup_file.with_name(f".{backup_file.name}.{os.getpid()}.tmp")
            tmp_b.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp_b, 0o644)
            os.replace(tmp_b, backup_file)

    base_cmd = _build_user_gui_cmd(uid, gid, username, uhome)
    wp_uri = f"file://{wp_path}"

    if not kiosk_locked:
        if fit_norm == "fill" and not normalize_wallpaper_fit(fit_mode):
            res = subprocess.run(
                [*base_cmd, "plasma-apply-wallpaperimage", wp_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
            )
            if res.returncode == 0:
                sig_file.parent.mkdir(parents=True, exist_ok=True)
                sig_file.write_text(cur_sig, encoding="utf-8")
                return True

        js = (
            'var ds = desktops(); for (var i = 0; i < ds.length; i++) {'
            ' var d = ds[i]; d.wallpaperPlugin = "org.kde.image";'
            ' d.currentConfigGroup = ["Wallpaper", "org.kde.image", "General"];'
            f' d.writeConfig("Image", "{wp_uri}");'
            f' d.writeConfig("FillMode", {fill_int});'
            f' d.writeConfig("Color", "{DEFAULT_WALLPAPER_BG_COLOR}"); }}'
        )
        res2 = subprocess.run(
            [*base_cmd, "busctl", "--user", "call", "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell", "evaluateScript", "s", js],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
        )
        if res2.returncode == 0:
            sig_file.parent.mkdir(parents=True, exist_ok=True)
            sig_file.write_text(cur_sig, encoding="utf-8")
            return True

    # Kiosk-safe path (R-16): stop plasmashell, patch appletsrc directly, restart plasmashell
    if appletsrc.is_file():
        subprocess.run(
            [*base_cmd, "systemctl", "--user", "stop", "plasma-plasmashell.service"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
        )
        update_appletsrc_wallpaper(appletsrc, wp_uri, uid, gid, fill_mode=fill_int, bg_color=DEFAULT_WALLPAPER_BG_COLOR)
        subprocess.run(
            [*base_cmd, "systemctl", "--user", "start", "plasma-plasmashell.service"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
        )
        sig_file.parent.mkdir(parents=True, exist_ok=True)
        sig_file.write_text(cur_sig, encoding="utf-8")
        return True
    return False


def revert_plasma_wallpaper(
    config: AgentConfig,
    uid: int,
    gid: int,
    username: str,
    uhome: str,
) -> bool:
    """Restore original desktop wallpaper (or distro default) when desktop_wallpaper GPO is unset/disabled (R-04)."""
    sig_file = Path(config.run_dir) / f"wp_applied_{uid}"
    backup_file = Path(config.cache_dir) / f"desktop-wp-orig-{uid}.json"
    appletsrc = Path(uhome) / ".config" / "plasma-org.kde.plasma.desktop-appletsrc"

    had_sig = sig_file.is_file() and sig_file.read_text(encoding="utf-8", errors="ignore").strip().startswith("set:")
    needs_revert = backup_file.is_file() or had_sig or _appletsrc_has_gpo_wallpaper(appletsrc)
    if not needs_revert:
        return False
    if not os.path.exists(f"/run/user/{uid}/bus") or not appletsrc.is_file():
        return False

    restore_map: dict[str, dict[str, str | None]] = {}
    if backup_file.is_file():
        try:
            loaded = json.loads(backup_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                restore_map = loaded
        except Exception:
            restore_map = {}

    base_cmd = _build_user_gui_cmd(uid, gid, username, uhome)
    subprocess.run(
        [*base_cmd, "systemctl", "--user", "stop", "plasma-plasmashell.service"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
    )
    update_appletsrc_wallpaper(appletsrc, None, uid, gid, restore_map=restore_map)
    subprocess.run(
        [*base_cmd, "systemctl", "--user", "start", "plasma-plasmashell.service"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
    )
    backup_file.unlink(missing_ok=True)
    sig_file.unlink(missing_ok=True)
    return True
