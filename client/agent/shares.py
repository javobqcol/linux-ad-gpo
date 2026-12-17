# SPDX-License-Identifier: GPL-3.0-or-later
"""SMB3 (Kerberos SSO) and Kerberized NFSv4 network share mounting per active user."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import AgentConfig

NFS_SEC_MODES: frozenset[str] = frozenset({"krb5", "krb5i", "krb5p", "sys"})
SELINUX_ENFORCE_PATH = Path("/sys/fs/selinux/enforce")
KCM_SOCKET_PATH = Path("/run/.heim_org.h5l.kcm-socket")


def is_selinux_enforcing(enforce_path: Path = SELINUX_ENFORCE_PATH) -> bool:
    """Return True when the kernel is actively enforcing SELinux policy."""
    try:
        return enforce_path.read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False


def build_mount_command(
    *args: str,
    selinux_enforcing: bool | None = None,
    systemd_run_path: str | None = None,
    mount_path: str | None = None,
    krb5_ccname: str = "",
) -> list[str]:
    """Build a mount command, transitioning to mount_t under SELinux Enforcing.

    On Fedora 45+ (selinux-policy cifsutils module), cifs.upcall runs confined in
    cifs_helper_t and is only permitted to inspect /proc/<pid> of mount_t (or
    userdomain), not unconfined_service_t. While unconfined_service_t cannot
    directly transition to mount_t via runcon, systemd (init_t) owns the native
    init_t + mount_exec_t -> mount_t transition, so invoking mount through a
    transient systemd-run unit satisfies SELinux Enforcing with zero custom policy.
    """
    enforcing = is_selinux_enforcing() if selinux_enforcing is None else selinux_enforcing
    if enforcing:
        srun = shutil.which("systemd-run") if systemd_run_path is None else systemd_run_path
        mnt_bin = (shutil.which("mount") or "/usr/bin/mount") if mount_path is None else mount_path
        if srun and mnt_bin:
            cmd = [srun, "--wait", "--collect", "--quiet"]
            if krb5_ccname:
                cmd.extend(["-E", f"KRB5CCNAME={krb5_ccname}"])
            cmd.extend(["--", mnt_bin, *args])
            return cmd
    return ["mount", *args]


def _kcm_active(kcm_socket: Path = KCM_SOCKET_PATH) -> bool:
    return kcm_socket.exists()


def normalize_nfs_sec(raw_sec: Any) -> str:
    sec = str(raw_sec or "krb5").strip().lower()
    return sec if sec in NFS_SEC_MODES else "krb5"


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


def detect_user_krb5_ccache(uid: int) -> str:
    """Discover the active user's Kerberos ccache (KRB5CCNAME env, /run/user/<uid>, or /tmp)."""
    try:
        pids = subprocess.check_output(
            ["pgrep", "-u", str(uid)], text=True, stderr=subprocess.DEVNULL, timeout=3
        ).split()
    except Exception:
        pids = []

    for pid in pids[:25]:
        env_path = Path(f"/proc/{pid}/environ")
        if not env_path.is_file():
            continue
        try:
            for item in env_path.read_bytes().split(b"\x00"):
                if item.startswith(b"KRB5CCNAME="):
                    val = item.split(b"=", 1)[1].decode("utf-8", errors="ignore").strip()
                    if val:
                        return val
        except OSError:
            continue

    file_candidates: list[Path] = []
    for base, pattern in (
        (Path(f"/run/user/{uid}"), "krb5cc*"),
        (Path("/tmp"), f"krb5cc_{uid}_*"),
        (Path("/tmp"), f"krb5cc_{uid}"),
    ):
        if base.is_dir():
            for cand in base.glob(pattern):
                if cand.is_file():
                    file_candidates.append(cand)
    if file_candidates:
        newest = max(file_candidates, key=lambda p: p.stat().st_mtime)
        return f"FILE:{newest}"
    return ""


def ensure_standard_file_ccache(uid: int, gid: int, ccname: str, *, tmp_dir: Path = Path("/tmp")) -> str:
    """Sync a FILE: ccache to /tmp/krb5cc_<uid> (0600) so cifs.upcall and rpc.gssd always find it."""
    if not ccname:
        return ""
    file_path: Path | None = None
    if ccname.startswith("FILE:"):
        file_path = Path(ccname[5:])
    elif ccname.startswith("/"):
        file_path = Path(ccname)
    if file_path is None or not file_path.is_file():
        return ccname

    cc_std = tmp_dir / f"krb5cc_{uid}"
    try:
        if file_path.resolve() != cc_std.resolve():
            if (not cc_std.is_file()) or (file_path.stat().st_mtime > cc_std.stat().st_mtime):
                tmp_cc = tmp_dir / f".krb5cc_{uid}.{os.getpid()}.tmp"
                tmp_cc.write_bytes(file_path.read_bytes())
                if os.geteuid() == 0:
                    os.chown(tmp_cc, uid, gid)
                os.chmod(tmp_cc, 0o600)
                os.replace(tmp_cc, cc_std)
        return f"FILE:{cc_std}"
    except OSError:
        return ccname


def build_smb_mount_options(username: str, uid: int, gid: int, mode: str) -> str:
    clean_mode = "rw" if mode == "rw" else "ro"
    return f"username={username},sec=krb5,cruid={uid},uid={uid},gid={gid},vers=3.0,{clean_mode},file_mode=0664,dir_mode=0775,soft"


def build_nfs_mount_options(mode: str, sec: str = "krb5") -> str:
    clean_mode = "rw" if mode == "rw" else "ro"
    clean_sec = normalize_nfs_sec(sec)
    return f"{clean_mode},sec={clean_sec},soft,timeo=50,retrans=2"


def _mount_matches_desired(existing: dict[str, Any], proto: str, source: str, mode: str, sec: str) -> bool:
    cur_mode = "rw" if "rw" in existing["opts"] else "ro"
    if cur_mode != mode:
        return False
    if proto == "smb":
        if existing["source"].rstrip("/").lower() != source.rstrip("/").lower():
            return False
        return existing["fstype"] in ("cifs", "smb3")
    if existing["source"].rstrip("/") != source.rstrip("/"):
        return False
    if not existing["fstype"].startswith("nfs"):
        return False
    sec_opts = {o for o in existing["opts"] if o.startswith("sec=")}
    if sec_opts and f"sec={sec}" not in sec_opts:
        return False
    return True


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
        if not isinstance(item, dict) or item.get("enabled", True) is False:
            continue
        proto = str(item.get("protocol") or "smb").strip().lower()
        source = str(item.get("source") or "").strip().rstrip(",;")
        mode = "rw" if str(item.get("mode") or "ro").strip().lower() == "rw" else "ro"
        raw_name = str(item.get("name") or "").strip() or source.rstrip("/").split("/")[-1]
        name = re.sub(r"[^A-Za-z0-9._ -]", "", raw_name).strip().lstrip(".")
        if proto not in ("smb", "nfs") or not source or not name:
            continue
        sec = normalize_nfs_sec(item.get("sec")) if proto == "nfs" else "krb5"
        desired[name] = {"protocol": proto, "source": source, "mode": mode, "sec": sec}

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

    user_ccname = ensure_standard_file_ccache(uid, gid, detect_user_krb5_ccache(uid))
    user_env = {**os.environ, "KRB5CCNAME": user_ccname} if user_ccname else dict(os.environ)

    machine_krb_ready = False
    eq_name = config.hostname_short
    for name, cfg in desired.items():
        mnt_path = user_mnt_base / name
        mnt_path.mkdir(parents=True, exist_ok=True)
        mnt_str = str(mnt_path)
        proto, source, mode, sec = cfg["protocol"], cfg["source"], cfg["mode"], cfg["sec"]

        existing_m = current_mounts.get(mnt_str)
        needs_mount = True
        if existing_m:
            if _mount_matches_desired(existing_m, proto, source, mode, sec):
                needs_mount = False
            else:
                subprocess.run(["umount", "-l", mnt_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

        mounted_ok = not needs_mount
        if needs_mount:
            if proto == "smb":
                opts_u = build_smb_mount_options(username, uid, gid, mode)
                res = subprocess.run(
                    build_mount_command("-t", "cifs", source, mnt_str, "-o", opts_u, krb5_ccname=user_ccname),
                    env=user_env, capture_output=True, text=True, timeout=12, check=False,
                )
                if res.returncode == 0:
                    mounted_ok = True
                else:
                    err_u = (res.stderr or res.stdout or "").strip()
                    sys.stderr.write(f"[linux-ad-gpo:shares] SMB user SSO mount failed for {source} ({mode}): {err_u}\n")
                    # Never silently fall back to machine account for rw user shares (breaks AD group write ACLs).
                    if mode == "ro" and eq_name:
                        mach_cc = "KCM:" if (_kcm_active() and is_selinux_enforcing()) else "/tmp/krb5cc_0"
                        if not machine_krb_ready:
                            subprocess.run(
                                ["kinit", "-k", f"{eq_name}$@{config.realm}"],
                                env={**os.environ, "KRB5CCNAME": mach_cc},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False,
                            )
                            machine_krb_ready = True
                        opts_m = f"sec=krb5,uid={uid},gid={gid},vers=3.0,ro,file_mode=0664,dir_mode=0775,soft"
                        res2 = subprocess.run(
                            build_mount_command("-t", "cifs", source, mnt_str, "-o", opts_m, krb5_ccname=mach_cc),
                            env={**os.environ, "KRB5CCNAME": mach_cc},
                            capture_output=True, text=True, timeout=12, check=False,
                        )
                        mounted_ok = res2.returncode == 0
            else:
                opts_n = build_nfs_mount_options(mode, sec)
                nfs_env = user_env if sec.startswith("krb5") else dict(os.environ)
                res = subprocess.run(
                    build_mount_command(
                        "-t", "nfs4", source, mnt_str, "-o", opts_n,
                        krb5_ccname=user_ccname if sec.startswith("krb5") else "",
                    ),
                    env=nfs_env, capture_output=True, text=True, timeout=12, check=False,
                )
                mounted_ok = res.returncode == 0
                if not mounted_ok:
                    err_n = (res.stderr or res.stdout or "").strip()
                    sys.stderr.write(f"[linux-ad-gpo:shares] NFSv4 mount failed for {source} ({mode}, sec={sec}): {err_n}\n")

        if mounted_ok:
            link_path = link_dir / name
            if link_path.is_symlink() and os.readlink(link_path) != mnt_str:
                link_path.unlink()
            if not link_path.exists():
                os.symlink(mnt_str, link_path)
            if link_path.is_symlink() and os.geteuid() == 0:
                os.lchown(link_path, uid, gid)
