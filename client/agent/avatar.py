# SPDX-License-Identifier: GPL-3.0-or-later
"""Sync Active Directory thumbnailPhoto to AccountsService and ~/.face.icon (KDE + GNOME)."""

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

VALID_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")
SAFE_USER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
DEFAULT_ACCOUNTS_DIR = Path("/var/lib/AccountsService")


def _is_valid_image(blob: bytes) -> bool:
    return bool(blob) and any(blob.startswith(m) for m in VALID_MAGIC)


def _write_bytes_atomic(path: Path, data: bytes, *, mode: int = 0o644, uid: int | None = None, gid: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    if uid is not None and gid is not None and os.geteuid() == 0:
        try:
            os.chown(tmp, uid, gid)
        except OSError:
            pass
    os.replace(tmp, path)


def _write_text_atomic(path: Path, text: str, *, mode: int = 0o644) -> None:
    _write_bytes_atomic(path, text.encode("utf-8"), mode=mode)


def _read_state(state_path: Path) -> dict[str, Any] | None:
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _update_accounts_user_file(user_cfg_path: Path, icon_path: str | None, *, expected_icon: str | None = None) -> None:
    """Set or clear Icon= in /var/lib/AccountsService/users/<user> while preserving all other fields."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # preserve exact key casing (Icon, Session, SystemAccount, ...)
    existing_mode = 0o644
    if user_cfg_path.is_file():
        try:
            existing_mode = user_cfg_path.stat().st_mode & 0o777
            cp.read(user_cfg_path, encoding="utf-8")
        except Exception:
            pass

    if icon_path:
        if not cp.has_section("User"):
            cp.add_section("User")
        if cp.get("User", "Icon", fallback="") == icon_path:
            return
        cp.set("User", "Icon", icon_path)
    else:
        if not cp.has_section("User") or not cp.has_option("User", "Icon"):
            return
        cur_icon = cp.get("User", "Icon", fallback="")
        if expected_icon and cur_icon != expected_icon:
            return
        cp.remove_option("User", "Icon")

    lines: list[str] = []
    for sec in cp.sections():
        lines.append(f"[{sec}]")
        for k, v in cp.items(sec):
            lines.append(f"{k}={v}")
        lines.append("")
    _write_text_atomic(user_cfg_path, "\n".join(lines).rstrip() + "\n", mode=existing_mode)


def _accounts_icon_matches(user_cfg_path: Path, icon_path: str) -> bool:
    if not user_cfg_path.is_file():
        return False
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    try:
        cp.read(user_cfg_path, encoding="utf-8")
    except Exception:
        return False
    return cp.get("User", "Icon", fallback="") == icon_path


def _notify_accounts_daemon(uid: int, icon_path: str) -> None:
    """Best-effort live D-Bus refresh via AccountsService so Plasma 6 / GNOME update without relog."""
    if os.geteuid() != 0 or not shutil.which("busctl"):
        return
    try:
        subprocess.run(
            [
                "busctl",
                "call",
                "org.freedesktop.Accounts",
                f"/org/freedesktop/Accounts/User{uid}",
                "org.freedesktop.Accounts.User",
                "SetIconFile",
                "s",
                icon_path,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except Exception:
        pass


def sync_user_avatar(
    config: AgentConfig,
    client: CoreApiClient,
    *,
    uid: int,
    gid: int,
    username: str,
    uhome: str,
    photo_sha: str,
    from_cache: bool = False,
    accounts_dir: Path = DEFAULT_ACCOUNTS_DIR,
) -> dict[str, Any]:
    """Sync AD thumbnailPhoto to AccountsService + ~/.face.icon with zero-tattooing revert."""
    clean_user = str(username or "").split("\\")[-1].split("@")[0].strip()
    if uid < 1000 or not clean_user or not SAFE_USER_RE.match(clean_user):
        return {"action": "skipped"}

    state_path = Path(config.cache_dir) / f"avatar-{uid}.json"
    state = _read_state(state_path)
    want_sha = str(photo_sha or "").strip().lower()

    icons_dir = Path(accounts_dir) / "icons"
    users_dir = Path(accounts_dir) / "users"
    icon_path = icons_dir / clean_user
    user_cfg_path = users_dir / clean_user
    face_path = Path(uhome) / ".face.icon"

    # Offline safety: never wipe a previously synced avatar when working from offline GPO cache.
    if from_cache and not want_sha:
        return {"action": "offline_preserved"}

    # No AD photo configured: revert only if previously managed by linux-ad-gpo.
    if not want_sha:
        if not state:
            return {"action": "noop"}
        managed_icon = str(state.get("managed_icon") or "")
        managed_face = str(state.get("managed_face") or "")
        if managed_icon:
            try:
                Path(managed_icon).unlink(missing_ok=True)
            except OSError:
                pass
            _update_accounts_user_file(user_cfg_path, None, expected_icon=managed_icon)
        if managed_face:
            try:
                Path(managed_face).unlink(missing_ok=True)
            except OSError:
                pass
        if Path(accounts_dir) == DEFAULT_ACCOUNTS_DIR:
            _notify_accounts_daemon(uid, "")
        try:
            state_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"action": "reverted"}

    # Already synced with matching SHA-256 and files intact -> zero network/disk I/O.
    if (
        state
        and state.get("sha256") == want_sha
        and icon_path.is_file()
        and (not os.path.isdir(uhome) or face_path.is_file())
        and _accounts_icon_matches(user_cfg_path, str(icon_path))
    ):
        return {"action": "unchanged", "sha256": want_sha}

    blob = client.download_user_photo(clean_user)
    if not blob or not _is_valid_image(blob):
        return {"action": "download_failed"}

    actual_sha = hashlib.sha256(blob).hexdigest()
    _write_bytes_atomic(icon_path, blob, mode=0o644)
    _update_accounts_user_file(user_cfg_path, str(icon_path))

    written_face = ""
    if os.path.isdir(uhome):
        _write_bytes_atomic(face_path, blob, mode=0o644, uid=uid, gid=gid)
        written_face = str(face_path)

    if Path(accounts_dir) == DEFAULT_ACCOUNTS_DIR:
        _notify_accounts_daemon(uid, str(icon_path))

    new_state = {
        "sha256": actual_sha,
        "managed_icon": str(icon_path),
        "managed_face": written_face,
    }
    _write_text_atomic(state_path, json.dumps(new_state, indent=2) + "\n", mode=0o600)
    return {"action": "updated", "sha256": actual_sha}
