# SPDX-License-Identifier: GPL-3.0-or-later
"""Selective XDG Folder Redirection over mounted SMB3/NFSv4 shares with offline fallback.

Uses official freedesktop ~/.config/user-dirs.dirs so KDE Plasma 6 and GNOME both honor
redirected folders (Desktop, Documents, Downloads, Pictures, Music, Videos) while keeping
~/.config, ~/.cache, and ~/.local strictly local.

Offline-safe & zero-tattooing:
  - Redirects ONLY when the backing ~/Shares/<share> mountpoint is actively mounted in /proc/mounts.
  - Snapshots the pre-GPO user-dirs.dirs once into /var/cache/linux-ad-gpo/.
  - Automatically restores local folders if offline, disabled, or unlinked.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .config import AgentConfig
from .shares import read_proc_mounts

GPO_USER_DIRS_MARKER = "# Managed by linux-ad-gpo (folder_redirection)"
SHARE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")

XDG_FOLDER_MAP: dict[str, tuple[str, str]] = {
    "DESKTOP": ("XDG_DESKTOP_DIR", "Desktop"),
    "DOCUMENTS": ("XDG_DOCUMENTS_DIR", "Documents"),
    "DOWNLOAD": ("XDG_DOWNLOAD_DIR", "Downloads"),
    "PICTURES": ("XDG_PICTURES_DIR", "Pictures"),
    "MUSIC": ("XDG_MUSIC_DIR", "Music"),
    "VIDEOS": ("XDG_VIDEOS_DIR", "Videos"),
}


def _safe_chown(path: Path, uid: int, gid: int) -> None:
    if os.geteuid() == 0:
        try:
            os.chown(path, uid, gid)
        except OSError:
            pass


def _parse_user_dirs(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"')
        if k.startswith("XDG_") and k.endswith("_DIR"):
            out[k] = v
    return out


def _render_user_dirs(entries: dict[str, str]) -> str:
    lines = [GPO_USER_DIRS_MARKER]
    for key in (
        "XDG_DESKTOP_DIR",
        "XDG_DOWNLOAD_DIR",
        "XDG_TEMPLATES_DIR",
        "XDG_PUBLICSHARE_DIR",
        "XDG_DOCUMENTS_DIR",
        "XDG_MUSIC_DIR",
        "XDG_PICTURES_DIR",
        "XDG_VIDEOS_DIR",
    ):
        val = entries.get(key)
        if val:
            lines.append(f'{key}="{val}"')
    return "\n".join(lines) + "\n"


def _restore_original(user_dirs_file: Path, snapshot_file: Path, uid: int, gid: int) -> bool:
    if not user_dirs_file.is_file():
        snapshot_file.unlink(missing_ok=True)
        return False
    cur_txt = user_dirs_file.read_text(encoding="utf-8", errors="ignore")
    if GPO_USER_DIRS_MARKER not in cur_txt:
        return False
    if snapshot_file.is_file():
        orig_txt = snapshot_file.read_text(encoding="utf-8", errors="ignore")
        if orig_txt == "__ABSENT__\n":
            user_dirs_file.unlink(missing_ok=True)
        else:
            tmp = user_dirs_file.with_name(f".{user_dirs_file.name}.{os.getpid()}.tmp")
            tmp.write_text(orig_txt, encoding="utf-8")
            _safe_chown(tmp, uid, gid)
            os.chmod(tmp, 0o644)
            os.replace(tmp, user_dirs_file)
        snapshot_file.unlink(missing_ok=True)
        return True
    # No snapshot available: reset managed file back to clean local $HOME defaults
    defaults = {xdg_k: f"$HOME/{sub}" for xdg_k, sub in XDG_FOLDER_MAP.values()}
    plain = "\n".join(f'{k}="{v}"' for k, v in defaults.items()) + "\n"
    tmp = user_dirs_file.with_name(f".{user_dirs_file.name}.{os.getpid()}.tmp")
    tmp.write_text(plain, encoding="utf-8")
    _safe_chown(tmp, uid, gid)
    os.chmod(tmp, 0o644)
    os.replace(tmp, user_dirs_file)
    return True


def _resolve_share_dir(home_path: Path, share_name: str) -> tuple[str, Path]:
    """Match ~/Shares/<share> exact-first, then case-insensitively (SMB share names are case-insensitive)."""
    shares_dir = home_path / "Shares"
    exact = shares_dir / share_name
    if exact.exists():
        return share_name, exact
    if shares_dir.is_dir():
        target_low = share_name.lower()
        for entry in sorted(shares_dir.iterdir(), key=lambda p: p.name):
            if entry.name.lower() == target_low:
                return entry.name, entry
    return share_name, exact


def sync_folder_redirection(
    config: AgentConfig,
    *,
    uid: int,
    gid: int,
    username: str,
    uhome: str | Path,
    rules: dict[str, Any],
    mounts: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Apply or safely revert selective XDG folder redirection into ~/Shares/<share>."""
    if uid < 1000 or not username:
        return {"active": False, "changed": False, "offline_fallback": False}

    home_path = Path(uhome)
    if not home_path.is_dir():
        return {"active": False, "changed": False, "offline_fallback": False}

    user_dirs_file = home_path / ".config" / "user-dirs.dirs"
    snapshot_file = Path(config.cache_dir) / f"user-dirs-orig-{uid}.dirs"

    enabled = rules.get("folder_redirection_enabled") is True
    share_name = str(rules.get("folder_redirection_share") or "").strip().lstrip(".")
    raw_folders = rules.get("folder_redirection_folders") if isinstance(rules.get("folder_redirection_folders"), list) else []
    folders = [str(f).strip().upper() for f in raw_folders if str(f).strip().upper() in XDG_FOLDER_MAP]
    per_user = bool(rules.get("folder_redirection_per_user_subdir", True))

    if not enabled or not share_name or not SHARE_NAME_RE.match(share_name) or not folders:
        reverted = _restore_original(user_dirs_file, snapshot_file, uid, gid)
        return {"active": False, "changed": reverted, "offline_fallback": False}

    resolved_share_name, share_root = _resolve_share_dir(home_path, share_name)
    active_mounts = mounts if mounts is not None else read_proc_mounts()
    resolved_root = str(share_root.resolve()) if share_root.exists() else str(share_root)
    is_mounted = (str(share_root) in active_mounts) or (resolved_root in active_mounts)
    if not is_mounted:
        reverted = _restore_original(user_dirs_file, snapshot_file, uid, gid)
        return {"active": False, "changed": reverted, "offline_fallback": True}

    # Snapshot pre-GPO user-dirs.dirs once for zero-tattooing revert
    if not snapshot_file.is_file():
        snapshot_file.parent.mkdir(parents=True, exist_ok=True)
        if user_dirs_file.is_file():
            orig = user_dirs_file.read_text(encoding="utf-8", errors="ignore")
            if GPO_USER_DIRS_MARKER not in orig:
                snapshot_file.write_text(orig, encoding="utf-8")
        else:
            snapshot_file.write_text("__ABSENT__\n", encoding="utf-8")

    # Build base entries from original snapshot (if any) so non-redirected XDG dirs keep user/locale values
    base_entries: dict[str, str] = {xdg_k: f"$HOME/{sub}" for xdg_k, sub in XDG_FOLDER_MAP.values()}
    if snapshot_file.is_file():
        snap_txt = snapshot_file.read_text(encoding="utf-8", errors="ignore")
        if snap_txt != "__ABSENT__\n":
            base_entries.update(_parse_user_dirs(snap_txt))

    safe_user = re.sub(r"[^A-Za-z0-9._-]+", "_", username)
    rel_base = f"Shares/{resolved_share_name}/{safe_user}" if per_user else f"Shares/{resolved_share_name}"
    target_base = home_path / rel_base

    redirected: list[str] = []
    for fkey in folders:
        xdg_key, sub_name = XDG_FOLDER_MAP[fkey]
        target_dir = target_base / sub_name
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            _safe_chown(target_base, uid, gid)
            _safe_chown(target_dir, uid, gid)
        except OSError:
            continue
        base_entries[xdg_key] = f"$HOME/{rel_base}/{sub_name}"
        redirected.append(fkey)

    if not redirected:
        reverted = _restore_original(user_dirs_file, snapshot_file, uid, gid)
        return {"active": False, "changed": reverted, "offline_fallback": True}

    desired = _render_user_dirs(base_entries)
    user_dirs_file.parent.mkdir(parents=True, exist_ok=True)
    _safe_chown(user_dirs_file.parent, uid, gid)
    if user_dirs_file.is_file() and user_dirs_file.read_text(encoding="utf-8", errors="ignore") == desired:
        return {"active": True, "changed": False, "offline_fallback": False, "folders": redirected}

    tmp = user_dirs_file.with_name(f".{user_dirs_file.name}.{os.getpid()}.tmp")
    tmp.write_text(desired, encoding="utf-8")
    _safe_chown(tmp, uid, gid)
    os.chmod(tmp, 0o644)
    os.replace(tmp, user_dirs_file)
    return {"active": True, "changed": True, "offline_fallback": False, "folders": redirected}
