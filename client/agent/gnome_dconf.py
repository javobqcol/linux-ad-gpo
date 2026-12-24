# SPDX-License-Identifier: GPL-3.0-or-later
"""Native GNOME dconf system-database backend with mandatory locks and zero-tattooing revert.

Uses the official GNOME dconf contract:
  - /etc/dconf/profile/user       (ensures `user-db:user` + `system-db:gpo`)
  - /etc/dconf/db/gpo.d/00-linux-ad-gpo
  - /etc/dconf/db/gpo.d/locks/00-linux-ad-gpo
  - `dconf update`

Automatically no-ops on pure KDE workstations where GNOME desktop schemas or `dconf`
are not installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .system_rules import DEFAULT_WALLPAPER_BG_COLOR

GNOME_WALLPAPER_FIT_MAP: dict[str, str] = {
    "fill": "zoom",
    "fit": "scaled",
    "center": "centered",
    "stretch": "stretched",
}

GNOME_SCHEMA_MARKERS = (
    "org.gnome.desktop.background.gschema.xml",
    "org.gnome.desktop.lockdown.gschema.xml",
    "org.gnome.desktop.screensaver.gschema.xml",
)


def is_gnome_present(
    *,
    schemas_dir: str | Path = "/usr/share/glib-2.0/schemas",
    dconf_bin: str | None = None,
) -> bool:
    """Return True when `dconf` and at least one GNOME desktop GSchema are installed."""
    if not (dconf_bin or shutil.which("dconf")):
        return False
    sdir = Path(schemas_dir)
    if not sdir.is_dir():
        return False
    return any((sdir / name).is_file() for name in GNOME_SCHEMA_MARKERS)


def resolve_gnome_picture_option(fit_mode: Any) -> str:
    """Map core wallpaper fit mode to GNOME org.gnome.desktop.background picture-options."""
    key = str(fit_mode or "fill").strip().lower()
    return GNOME_WALLPAPER_FIT_MAP.get(key, "zoom")


def _to_file_uri(path: str) -> str:
    p = str(path or "").strip()
    if not p:
        return ""
    if p.startswith("file://"):
        return p
    return Path(p).resolve().as_uri()


def _dconf_str(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


DEFAULT_GNOME_EXT_DIRS: tuple[Path, ...] = (
    Path("/etc/linux-ad-gpo/gnome-extensions.d"),
    Path("/run/linux-ad-gpo/gnome-extensions.d"),
)


def read_allowed_gnome_extensions(dirs: tuple[Path, ...] | list[Path] = DEFAULT_GNOME_EXT_DIRS) -> list[str]:
    """Read neutral Contract v1 system extension UUID allowlist drop-ins (*.list)."""
    found: list[str] = []
    seen: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.list")):
            if not f.is_file():
                continue
            try:
                for raw in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "@" not in line:
                        continue
                    if "'" in line or '"' in line or "\n" in line:
                        continue
                    if line not in seen:
                        seen.add(line)
                        found.append(line)
            except OSError:
                continue
    return found


def render_gnome_dconf(
    rules: dict[str, Any],
    *,
    desktop_wallpaper_path: str = "",
    lockscreen_wallpaper_path: str = "",
    allowed_extensions: list[str] | None = None,
) -> tuple[str, str]:
    """Render (db_keyfile_text, locks_text) from resolved core GPO rules.

    Returns ("", "") when no GNOME-applicable rules are active.
    """
    sections: dict[str, dict[str, str]] = {}
    locks: list[str] = []

    def set_key(section: str, key: str, value: str, *, lock: bool = True) -> None:
        sections.setdefault(section, {})[key] = value
        if lock:
            lock_path = f"/{section}/{key}"
            if lock_path not in locks:
                locks.append(lock_path)

    # 1. Desktop wallpaper + dark fill color (#0f172a for fit/center)
    if rules.get("desktop_wallpaper") is True and desktop_wallpaper_path:
        uri = _dconf_str(_to_file_uri(desktop_wallpaper_path))
        opt = _dconf_str(resolve_gnome_picture_option(rules.get("desktop_wallpaper_fit")))
        bg = _dconf_str(DEFAULT_WALLPAPER_BG_COLOR)
        sec = "org/gnome/desktop/background"
        set_key(sec, "picture-uri", uri)
        set_key(sec, "picture-uri-dark", uri)
        set_key(sec, "picture-options", opt)
        set_key(sec, "primary-color", bg)
        set_key(sec, "color-shading-type", "'solid'")

    # 2. Lockscreen / screensaver wallpaper
    if rules.get("lockscreen_wallpaper") is True and lockscreen_wallpaper_path:
        uri = _dconf_str(_to_file_uri(lockscreen_wallpaper_path))
        opt = _dconf_str(resolve_gnome_picture_option(rules.get("lockscreen_wallpaper_fit")))
        bg = _dconf_str(DEFAULT_WALLPAPER_BG_COLOR)
        sec = "org/gnome/desktop/screensaver"
        set_key(sec, "picture-uri", uri)
        set_key(sec, "picture-options", opt)
        set_key(sec, "primary-color", bg)
        set_key(sec, "color-shading-type", "'solid'")

    # 3. Screen autolock & idle timeout
    auto_lock = rules.get("screen_lock_autolock")
    if auto_lock is True:
        try:
            l_min = max(1, min(480, int(rules.get("screen_lock_timeout_minutes") or 10)))
        except (TypeError, ValueError):
            l_min = 10
        set_key("org/gnome/desktop/session", "idle-delay", f"uint32 {l_min * 60}")
        set_key("org/gnome/desktop/screensaver", "lock-enabled", "true")
        set_key("org/gnome/desktop/screensaver", "lock-delay", "uint32 0")
    elif auto_lock is False or rules.get("kiosk_lock_screen") is True:
        set_key("org/gnome/desktop/screensaver", "lock-enabled", "false")
        set_key("org/gnome/desktop/session", "idle-delay", "uint32 0")
    elif rules.get("screen_off_minutes"):
        try:
            s_min = max(1, min(480, int(rules["screen_off_minutes"])))
        except (TypeError, ValueError):
            s_min = 0
        if s_min > 0:
            set_key("org/gnome/desktop/session", "idle-delay", f"uint32 {s_min * 60}")

    # 4. Desktop lockdown (official org.gnome.desktop.lockdown schema)
    if rules.get("kiosk_lock_screen") is True:
        set_key("org/gnome/desktop/lockdown", "disable-lock-screen", "true")
    if rules.get("kiosk_user_switching") is True:
        set_key("org/gnome/desktop/lockdown", "disable-user-switching", "true")
    if (
        rules.get("kiosk_run_command") is True
        or rules.get("kiosk_shell_access") is True
        or rules.get("block_terminal_apps") is True
    ):
        set_key("org/gnome/desktop/lockdown", "disable-command-line", "true")
    if (
        rules.get("kiosk_unlocked_desktop") is True
        or rules.get("kiosk_configure_locked") is True
    ):
        ext_list = read_allowed_gnome_extensions() if allowed_extensions is None else list(allowed_extensions)
        if ext_list:
            # GNOME's disable-user-extensions=true also disables /usr/share/gnome-shell/extensions/.
            # Lock an explicit allowlist + forbid user installs instead.
            quoted = ", ".join(f"'{u}'" for u in ext_list)
            set_key("org/gnome/shell", "disable-user-extensions", "false")
            set_key("org/gnome/shell", "enabled-extensions", f"[{quoted}]")
            set_key("org/gnome/shell", "allow-extension-installation", "false")
        else:
            set_key("org/gnome/shell", "disable-user-extensions", "true")

    # 5. Power / sleep inhibition
    if rules.get("disable_sleep") is True:
        set_key("org/gnome/settings-daemon/plugins/power", "sleep-inactive-ac-type", "'nothing'")
        set_key("org/gnome/settings-daemon/plugins/power", "sleep-inactive-battery-type", "'nothing'")

    # 6. Low visual effects / animations
    if rules.get("kwin_low_effects") is True:
        set_key("org/gnome/desktop/interface", "enable-animations", "false")

    if not sections:
        return "", ""

    header = "# Managed by linux-ad-gpo — do not edit manually\n"
    blocks: list[str] = [header]
    for sec in sorted(sections.keys()):
        lines = [f"[{sec}]"]
        for k, v in sections[sec].items():
            lines.append(f"{k}={v}")
        blocks.append("\n".join(lines) + "\n")

    db_text = "\n".join(blocks)
    locks_text = header + "\n".join(locks) + "\n" if locks else ""
    return db_text, locks_text


def _ensure_dconf_profile(profile_file: Path) -> bool:
    """Ensure /etc/dconf/profile/user loads `user-db:user` and `system-db:gpo`."""
    existing = profile_file.read_text(encoding="utf-8", errors="ignore").splitlines() if profile_file.is_file() else []
    stripped = [line.strip() for line in existing]
    out = list(existing)
    if "user-db:user" not in stripped:
        out.insert(0, "user-db:user")
    if "system-db:gpo" not in stripped:
        out.append("system-db:gpo")
    desired = "\n".join(out).rstrip() + "\n"
    old = profile_file.read_text(encoding="utf-8", errors="ignore") if profile_file.is_file() else None
    if old == desired:
        return False
    profile_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = profile_file.with_name(f".{profile_file.name}.{os.getpid()}.tmp")
    tmp.write_text(desired, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, profile_file)
    return True


def _write_if_changed(path: Path, text: str) -> bool:
    old = path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else None
    if old == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return True


def sync_gnome_dconf(
    rules: dict[str, Any],
    *,
    desktop_wallpaper_path: str = "",
    lockscreen_wallpaper_path: str = "",
    dconf_root: str | Path = "/etc/dconf",
    schemas_dir: str | Path = "/usr/share/glib-2.0/schemas",
    force: bool = False,
) -> dict[str, bool]:
    """Apply or cleanly revert GNOME dconf GPO settings and run `dconf update` if changed."""
    dconf_bin = shutil.which("dconf")
    if not force and not is_gnome_present(schemas_dir=schemas_dir, dconf_bin=dconf_bin):
        return {"detected": False, "changed": False, "active": False}

    root = Path(dconf_root)
    profile_file = root / "profile" / "user"
    db_file = root / "db" / "gpo.d" / "00-linux-ad-gpo"
    locks_file = root / "db" / "gpo.d" / "locks" / "00-linux-ad-gpo"

    db_text, locks_text = render_gnome_dconf(
        rules,
        desktop_wallpaper_path=desktop_wallpaper_path,
        lockscreen_wallpaper_path=lockscreen_wallpaper_path,
    )

    changed = False
    active = bool(db_text)

    if active:
        if _ensure_dconf_profile(profile_file):
            changed = True
        if _write_if_changed(db_file, db_text):
            changed = True
        if locks_text:
            if _write_if_changed(locks_file, locks_text):
                changed = True
        elif locks_file.exists():
            locks_file.unlink()
            changed = True
    else:
        if db_file.exists():
            db_file.unlink()
            changed = True
        if locks_file.exists():
            locks_file.unlink()
            changed = True

    if changed:
        subprocess.run(
            [dconf_bin or "dconf", "update"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )

    return {"detected": True, "changed": changed, "active": active}
