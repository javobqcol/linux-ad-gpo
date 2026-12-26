# SPDX-License-Identifier: GPL-3.0-or-later
"""Async Offline Folder Sync ("Roaming Light" for unstable Wi-Fi / laptops).

Keeps user files 100% on local SSD (zero UI freezes when Wi-Fi drops) and syncs
selected XDG folders asynchronously using compressed rsync over Kerberos GSSAPI SSH.
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_FOLDERS: tuple[str, ...] = ("Documents", "Desktop", "Pictures")

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".cache",
    ".local/share/Trash",
    "node_modules",
    "__pycache__",
    "*.iso",
    "*.tmp",
    "*.part",
    "*.swp",
)

HOST_RE = re.compile(r"^[A-Za-z0-9._-]{1,253}$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SIZE_RE = re.compile(r"^\d+[kKmMgG]?$")


def build_rsync_command(
    src: str,
    dst: str,
    *,
    max_size: str = "50m",
    bwlimit_kbps: int = 0,
    excludes: list[str] | tuple[str, ...] = DEFAULT_EXCLUDES,
    timeout_sec: int = 8,
    dry_run: bool = False,
) -> list[str]:
    """Build a safe, compressed rsync-over-Kerberos-SSH command."""
    ssh_cmd = (
        f"ssh -o GSSAPIAuthentication=yes -o BatchMode=yes "
        f"-o ConnectTimeout={max(2, int(timeout_sec))} "
        f"-o StrictHostKeyChecking=accept-new"
    )
    cmd = ["rsync", "-az", "--update", "-e", ssh_cmd]
    if dry_run:
        cmd.append("--dry-run")
    ms = str(max_size or "").strip()
    if ms and SIZE_RE.match(ms):
        cmd.append(f"--max-size={ms}")
    if bwlimit_kbps and int(bwlimit_kbps) > 0:
        cmd.append(f"--bwlimit={int(bwlimit_kbps)}")
    for pat in excludes:
        p = str(pat or "").strip()
        if p:
            cmd += ["--exclude", p]
    cmd += [src, dst]
    return cmd


def _validate_target(username: str, remote_host: str, remote_base: str) -> str | None:
    if not USER_RE.match(username):
        return f"Invalid username: {username!r}"
    if not HOST_RE.match(remote_host):
        return f"Invalid remote host: {remote_host!r}"
    if not remote_base.startswith("/") or ".." in remote_base.split("/"):
        return f"Invalid remote base path: {remote_base!r}"
    return None


def sync_user_offline_folders(
    home_dir: str | Path,
    username: str,
    remote_host: str,
    remote_base: str,
    folders: list[str] | tuple[str, ...] = DEFAULT_FOLDERS,
    *,
    direction: str = "auto",
    max_size: str = "50m",
    bwlimit_kbps: int = 0,
    excludes: list[str] | tuple[str, ...] = DEFAULT_EXCLUDES,
    dry_run: bool = False,
    state_dir: str | Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Synchronize selected folders between local SSD and remote host safely.

    In `auto` mode, performs a safe pull-before-push on first run for a given
    user/host so a fresh workstation never overwrites newer remote data.
    """
    err = _validate_target(username, remote_host, remote_base)
    if err:
        return {"ok": False, "error": err, "steps": []}

    if not shutil.which("rsync") or not shutil.which("ssh"):
        return {"ok": False, "error": "rsync or ssh not available", "steps": []}

    home = Path(home_dir)
    if not home.is_dir():
        return {"ok": False, "error": f"Home directory not found: {home}", "steps": []}

    st_dir = Path(state_dir) if state_dir else (home / ".local" / "state" / "linux-ad-gpo")
    st_dir.mkdir(parents=True, exist_ok=True)
    lock_file = st_dir / "offline-sync.lock"
    stamp_file = st_dir / f"offline-sync-{remote_host}.pulled"

    with open(lock_file, "w", encoding="utf-8") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"ok": True, "skipped": True, "reason": "already_running", "steps": []}

        dir_norm = str(direction or "auto").strip().lower()
        first_time = not stamp_file.is_file()
        if dir_norm == "pull":
            phases = ("pull",)
        elif dir_norm == "push":
            phases = ("push",)
        else:
            phases = ("pull", "push") if first_time else ("push", "pull")

        steps: list[dict[str, Any]] = []
        base = remote_base.rstrip("/")
        for phase in phases:
            for folder in folders:
                clean = str(folder or "").strip().strip("/")
                if not clean or ".." in clean.split("/"):
                    continue
                local_dir = home / clean
                local_dir.mkdir(parents=True, exist_ok=True)
                local_arg = str(local_dir).rstrip("/") + "/"
                remote_arg = f"{username}@{remote_host}:{base}/{username}/{clean}/"
                src, dst = (remote_arg, local_arg) if phase == "pull" else (local_arg, remote_arg)
                cmd = build_rsync_command(
                    src,
                    dst,
                    max_size=max_size,
                    bwlimit_kbps=bwlimit_kbps,
                    excludes=excludes,
                    dry_run=dry_run,
                )
                try:
                    proc = runner(cmd, capture_output=True, text=True, timeout=60, check=False)
                except Exception as exc:
                    return {"ok": False, "error": str(exc), "steps": steps}
                steps.append({"phase": phase, "folder": clean, "rc": proc.returncode})
                if proc.returncode != 0:
                    msg = (proc.stderr or proc.stdout or f"rsync failed ({proc.returncode})").strip()
                    return {"ok": False, "error": msg, "steps": steps}
            if phase == "pull" and first_time and not dry_run:
                stamp_file.write_text("ok\n", encoding="utf-8")

        return {"ok": True, "phases": list(phases), "steps": steps}
