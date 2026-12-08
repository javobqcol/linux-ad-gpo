# SPDX-License-Identifier: GPL-3.0-or-later
"""SMB (Kerberos SSO) and NFS network share mounting per active user."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .config import AgentConfig


def read_proc_mounts() -> dict[str, dict[str, Any]]:
    mounts: dict[str, dict[str, Any]] = {}
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 4:
                    mounts[parts[1].replace("\\040", " ")] = {
                        "source": parts[0].replace("\\040", " "),
                        "fstype": parts[2],
                        "opts": set(parts[3].split(",")),
                    }
    except OSError:
        pass
    return mounts


def sync_shared_resources(
    config: AgentConfig,
    *,
    uid: int,
    gid: int,
    username: str,
    uhome: str,
    shared_list: list[Any],
) -> None:
    user_mnt_base = config.shares_base / username
    user_mnt_base.mkdir(parents=True, exist_ok=True, mode=0o755)
    link_dir = Path(uhome) / "Shares"

    desired: dict[str, dict[str, str]] = {}
    for item in shared_list or []:
        if not isinstance(item, dict):
            continue
        proto = str(item.get("protocol") or "smb").strip().lower()
        source = str(item.get("source") or "").strip()
        mode = "rw" if str(item.get("mode") or "ro").strip().lower() == "rw" else "ro"
        raw_name = str(item.get("name") or "").strip() or source.rstrip("/").split("/")[-1]
        name = re.sub(r"[^A-Za-z0-9._ -]", "", raw_name).strip().lstrip(".")
        if proto not in ("smb", "nfs") or not source or not name:
            continue
        desired[name] = {"protocol": proto, "source": source, "mode": mode}

    current_mounts = read_proc_mounts()
    for existing in list(user_mnt_base.iterdir()):
        if existing.name not in desired:
            mnt_str = str(existing)
            if mnt_str in current_mounts:
                subprocess.run(["umount", "-l", mnt_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            try:
                existing.rmdir()
            except OSError:
                pass

    shares_prefix = str(config.shares_base) + "/"
    if link_dir.is_dir():
        for entry in list(link_dir.iterdir()):
            if entry.is_symlink():
                try:
                    target_link = os.readlink(entry)
                except OSError:
                    continue
                if target_link.startswith(shares_prefix) and entry.name not in desired:
                    entry.unlink(missing_ok=True)

    if not desired:
        return

    link_dir.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(link_dir, uid, gid)

    machine_krb_ready = False
    eq_name = config.hostname_short
    for name, cfg in desired.items():
        mnt_path = user_mnt_base / name
        mnt_path.mkdir(parents=True, exist_ok=True)
        mnt_str = str(mnt_path)
        proto, source, mode = cfg["protocol"], cfg["source"], cfg["mode"]

        existing_m = current_mounts.get(mnt_str)
        needs_mount = True
        if existing_m:
            cur_mode = "rw" if "rw" in existing_m["opts"] else "ro"
            if existing_m["source"].rstrip("/").lower() == source.rstrip("/").lower() and cur_mode == mode:
                needs_mount = False
            else:
                subprocess.run(["umount", "-l", mnt_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

        mounted_ok = not needs_mount
        if needs_mount:
            if proto == "smb":
                cc_std = Path(f"/tmp/krb5cc_{uid}")
                cc_cands = sorted(Path("/tmp").glob(f"krb5cc_{uid}_*"), key=lambda x: x.stat().st_mtime, reverse=True)
                if cc_cands:
                    newest = cc_cands[0]
                    if (not cc_std.is_file()) or (newest.stat().st_mtime > cc_std.stat().st_mtime):
                        tmp_cc = Path(f"/tmp/.krb5cc_{uid}.tmp")
                        tmp_cc.write_bytes(newest.read_bytes())
                        if os.geteuid() == 0:
                            os.chown(tmp_cc, uid, gid)
                        os.chmod(tmp_cc, 0o600)
                        os.replace(tmp_cc, cc_std)

                opts_u = f"username={username},sec=krb5,cruid={uid},uid={uid},gid={gid},vers=3.0,{mode},file_mode=0664,dir_mode=0775,soft"
                res = subprocess.run(["mount", "-t", "cifs", source, mnt_str, "-o", opts_u], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12, check=False)
                if res.returncode == 0:
                    mounted_ok = True
                else:
                    if not machine_krb_ready and eq_name:
                        subprocess.run(
                            ["kinit", "-k", f"{eq_name}$@{config.realm}"],
                            env={**os.environ, "KRB5CCNAME": "/tmp/krb5cc_0"},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
                        )
                        machine_krb_ready = True
                    opts_m = f"sec=krb5,uid={uid},gid={gid},vers=3.0,{mode},file_mode=0664,dir_mode=0775,soft"
                    res2 = subprocess.run(
                        ["mount", "-t", "cifs", source, mnt_str, "-o", opts_m],
                        env={**os.environ, "KRB5CCNAME": "/tmp/krb5cc_0"},
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12, check=False,
                    )
                    mounted_ok = res2.returncode == 0
            else:
                res = subprocess.run(["mount", "-t", "nfs", source, mnt_str, "-o", f"{mode},soft,timeo=50,retrans=2"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12, check=False)
                mounted_ok = res.returncode == 0

        if mounted_ok:
            link_path = link_dir / name
            if link_path.is_symlink() and os.readlink(link_path) != mnt_str:
                link_path.unlink()
            if not link_path.exists():
                os.symlink(mnt_str, link_path)
            if link_path.is_symlink() and os.geteuid() == 0:
                os.lchown(link_path, uid, gid)
