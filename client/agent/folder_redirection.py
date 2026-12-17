# SPDX-License-Identifier: GPL-3.0-or-later
"""Selective Folder Redirection via kernel bind-mounts over mounted SMB3/NFSv4 shares.

Binds each selected folder from the mounted backing share
(`/run/linux-ad-gpo/shares/<user>/<share>[/<user>]/<Folder>`) directly onto the user's
real local XDG directory (`~/Documents`, `~/Documentos`, `~/Desktop`, etc., read from
`~/.config/user-dirs.dirs`) while keeping `~/.config`, `~/.cache`, and `~/.local` strictly
on local disk.

Why kernel `mount --bind` instead of rewriting `user-dirs.dirs`:
  - Works immediately across 100 % of apps (Dolphin & KDE Places `user-places.xbel`,
    GNOME Files, LibreOffice, browsers, Flatpak portals, CLI) without logout/relogin.
  - Preserves localized folder names (`~/Documentos`, `~/Escritorio`) while storing
    canonical directories (`Documents`, `Desktop`) on the file server.
  - Offline-safe & zero-tattooing: only mounts when the backing share is actively present
    in `/proc/mounts`, and cleanly `umount -l`s when offline, disabled, or unlinked
    (revealing local directories untouched underneath).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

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


def _restore_legacy_user_dirs(user_dirs_file: Path, snapshot_file: Path, uid: int, gid: int) -> bool:
    """Cleanly revert any pre-bind-mount user-dirs.dirs previously written by linux-ad-gpo."""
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


def _resolve_local_xdg_dir(home_path: Path, user_dirs: dict[str, str], xdg_key: str, default_sub: str) -> Path:
    """Resolve the user's real local XDG directory (preserving locale like ~/Documentos) safely inside $HOME."""
    raw = str(user_dirs.get(xdg_key) or "").strip()
    cand: Path | None = None
    if raw.startswith("$HOME/"):
        rel = raw[len("$HOME/"):].strip("/")
        if rel:
            cand = home_path / rel
    elif raw.startswith("/"):
        cand = Path(raw)

    home_resolved = home_path.resolve()
    shares_resolved = (home_path / "Shares").resolve() if (home_path / "Shares").exists() else (home_resolved / "Shares")

    if cand is not None:
        try:
            cand_norm = Path(os.path.normpath(str(cand)))
            if cand_norm != home_resolved and str(cand_norm).startswith(str(home_resolved) + os.sep):
                if cand_norm != shares_resolved and not str(cand_norm).startswith(str(shares_resolved) + os.sep):
                    return cand_norm
        except OSError:
            pass
    return home_path / default_sub


def _load_bind_state(state_path: Path) -> dict[str, dict[str, str]]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("mounts"), dict):
            return {str(k): v for k, v in data["mounts"].items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _save_bind_state(state_path: Path, mounts_map: dict[str, dict[str, str]]) -> None:
    if not mounts_map:
        state_path.unlink(missing_ok=True)
        return
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_name(f".{state_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"mounts": mounts_map}, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, state_path)


def _default_mount_bind(src: str, dst: str) -> tuple[bool, str]:
    res = subprocess.run(["mount", "--bind", src, dst], capture_output=True, text=True, timeout=10, check=False)
    return res.returncode == 0, (res.stderr or res.stdout or "").strip()


def _default_umount(dst: str) -> tuple[bool, str]:
    res = subprocess.run(["umount", "-l", dst], capture_output=True, text=True, timeout=10, check=False)
    return res.returncode == 0, (res.stderr or res.stdout or "").strip()


def sync_folder_redirection(
    config: AgentConfig,
    *,
    uid: int,
    gid: int,
    username: str,
    uhome: str | Path,
    rules: dict[str, Any],
    mounts: dict[str, dict[str, Any]] | None = None,
    mount_fn: Callable[[str, str], tuple[bool, str]] | None = None,
    umount_fn: Callable[[str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Apply or cleanly revert selective folder redirection via kernel bind-mounts."""
    if uid < 1000 or not username:
        return {"active": False, "changed": False, "offline_fallback": False}

    home_path = Path(uhome)
    if not home_path.is_dir():
        return {"active": False, "changed": False, "offline_fallback": False}

    user_dirs_file = home_path / ".config" / "user-dirs.dirs"
    legacy_snapshot = Path(config.cache_dir) / f"user-dirs-orig-{uid}.dirs"
    state_path = Path(config.cache_dir) / f"folder-redirection-{uid}.json"

    # Always heal any legacy user-dirs.dirs rewrite before inspecting local XDG paths
    changed = _restore_legacy_user_dirs(user_dirs_file, legacy_snapshot, uid, gid)

    do_mount = mount_fn or _default_mount_bind
    do_umount = umount_fn or _default_umount
    active_mounts = mounts if mounts is not None else read_proc_mounts()
    prev_binds = _load_bind_state(state_path)

    def _unmount_all(target_map: dict[str, dict[str, str]]) -> bool:
        did_change = False
        for mp in list(target_map.keys()):
            if mp in active_mounts:
                ok, err = do_umount(mp)
                if ok:
                    did_change = True
                    active_mounts.pop(mp, None)
                else:
                    sys.stderr.write(f"[linux-ad-gpo:folder_redirection] umount failed for {mp}: {err}\n")
        _save_bind_state(state_path, {})
        return did_change

    enabled = rules.get("folder_redirection_enabled") is True
    share_name = str(rules.get("folder_redirection_share") or "").strip().lstrip(".")
    raw_folders = rules.get("folder_redirection_folders") if isinstance(rules.get("folder_redirection_folders"), list) else []
    folders = [str(f).strip().upper() for f in raw_folders if str(f).strip().upper() in XDG_FOLDER_MAP]
    per_user = rules.get("folder_redirection_per_user_subdir") is not False

    if not enabled or not share_name or not SHARE_NAME_RE.match(share_name) or not folders:
        if prev_binds and _unmount_all(prev_binds):
            changed = True
        return {"active": False, "changed": changed, "offline_fallback": False}

    _resolved_name, share_root = _resolve_share_dir(home_path, share_name)
    resolved_root = str(share_root.resolve()) if share_root.exists() else str(share_root)
    is_mounted = (str(share_root) in active_mounts) or (resolved_root in active_mounts)
    if not is_mounted:
        if prev_binds and _unmount_all(prev_binds):
            changed = True
        return {"active": False, "changed": changed, "offline_fallback": True}

    user_dirs = _parse_user_dirs(user_dirs_file.read_text(encoding="utf-8", errors="ignore")) if user_dirs_file.is_file() else {}
    safe_user = re.sub(r"[^A-Za-z0-9._-]+", "_", username)
    remote_base = Path(resolved_root) / safe_user if per_user else Path(resolved_root)

    # Plan desired local_dir -> {remote, folder}
    desired_binds: dict[str, dict[str, str]] = {}
    for fkey in folders:
        xdg_key, sub_name = XDG_FOLDER_MAP[fkey]
        local_dir = _resolve_local_xdg_dir(home_path, user_dirs, xdg_key, sub_name)
        remote_dir = remote_base / sub_name
        desired_binds[str(local_dir)] = {"remote": str(remote_dir), "folder": fkey}

    # 1. Unmount previously managed bind-mounts that are no longer desired or changed target
    for mp, prev_info in list(prev_binds.items()):
        want = desired_binds.get(mp)
        if want is None or want["remote"] != prev_info.get("remote"):
            if mp in active_mounts:
                ok, err = do_umount(mp)
                if ok:
                    changed = True
                    active_mounts.pop(mp, None)
                else:
                    sys.stderr.write(f"[linux-ad-gpo:folder_redirection] umount failed for {mp}: {err}\n")

    # 2. Ensure remote & local directories exist and apply idempotent bind-mounts
    applied_binds: dict[str, dict[str, str]] = {}
    redirected: list[str] = []
    for mp, info in desired_binds.items():
        remote_dir = Path(info["remote"])
        local_dir = Path(mp)
        try:
            remote_dir.mkdir(parents=True, exist_ok=True)
            _safe_chown(remote_base, uid, gid)
            _safe_chown(remote_dir, uid, gid)
            local_dir.mkdir(parents=True, exist_ok=True)
            _safe_chown(local_dir, uid, gid)
        except OSError as exc:
            sys.stderr.write(f"[linux-ad-gpo:folder_redirection] dir prep failed for {mp}: {exc}\n")
            continue

        already_same = (mp in active_mounts) and (prev_binds.get(mp, {}).get("remote") == info["remote"])
        if already_same:
            applied_binds[mp] = info
            redirected.append(info["folder"])
            continue

        if mp in active_mounts:
            # Mountpoint already mounted by something else or stale — do not stack bind mounts
            applied_binds[mp] = info
            redirected.append(info["folder"])
            continue

        ok, err = do_mount(info["remote"], mp)
        if ok:
            changed = True
            active_mounts[mp] = {"source": info["remote"], "fstype": "bind", "opts": {"rw"}}
            applied_binds[mp] = info
            redirected.append(info["folder"])
        else:
            sys.stderr.write(f"[linux-ad-gpo:folder_redirection] bind-mount failed {info['remote']} -> {mp}: {err}\n")

    _save_bind_state(state_path, applied_binds)
    if not redirected:
        return {"active": False, "changed": changed, "offline_fallback": True}
    return {"active": True, "changed": changed, "offline_fallback": False, "folders": redirected}
