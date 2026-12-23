# SPDX-License-Identifier: GPL-3.0-or-later
"""Decoupled Samba share drop-in manager (/etc/samba/shares.d/*.conf -> /etc/samba/shares.conf).

Keeps /etc/samba/smb.conf strictly pure for Samba 4 AD DC ([global], [netlogon], [sysvol] +
``include = /etc/samba/shares.conf``) while confining optional DC-hosted shares under
``/srv/samba/shares/<name>`` with consistent POSIX + inheritable NTACL permissions.
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SHARE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
RESERVED_SHARES: frozenset[str] = frozenset({
    "global", "netlogon", "sysvol", "homes", "printers", "print$", "ipc$", "wallpapers",
})


VALID_SHARE_MODES: frozenset[str] = frozenset({"ro", "rw", "per-user"})


def normalize_share_mode(raw_mode: str) -> str:
    """Normalize share mode string; 'home' is accepted as an alias for 'per-user'."""
    m = str(raw_mode or "").strip().lower()
    if m == "home":
        return "per-user"
    if m in VALID_SHARE_MODES:
        return m
    return "ro"


@dataclass(frozen=True)
class ShareSpec:
    name: str
    path: str
    mode: str  # "ro" | "rw" | "per-user"
    group: str
    comment: str = ""


def validate_share_name(raw_name: str) -> str:
    name = str(raw_name or "").strip()
    if not SHARE_NAME_RE.match(name) or name.lower() in RESERVED_SHARES:
        raise ValueError(f"Invalid or reserved share name: '{raw_name}'")
    return name


def sanitize_group_name(raw_group: str) -> str:
    grp = re.sub(r'["\r\n\x00;`$]', "", str(raw_group or "").strip())
    return grp or "Domain Users"


def sanitize_comment(raw_comment: str) -> str:
    return re.sub(r"[\r\n\x00]", " ", str(raw_comment or "").strip())[:120]


def render_share_stanza(spec: ShareSpec) -> str:
    is_per_user = spec.mode == "per-user"
    ro = "yes" if spec.mode == "ro" else "no"
    lines = [
        f"# Managed by linux-ad-gpo-share ({spec.name}). Do not edit /etc/samba/smb.conf.",
        f"[{spec.name}]",
    ]
    if spec.comment:
        lines.append(f"    comment = {spec.comment}")
    if is_per_user:
        # Strict CREATOR-OWNER semantics: root is traverse/create-only (no listing),
        # hide unreadable hides other users' folders, new subfolders/files are 0700/0600.
        lines.extend([
            f"    path = {spec.path}",
            f"    read only = {ro}",
            "    browseable = yes",
            "    guest ok = no",
            f'    valid users = @"{spec.group}"',
            "    hide unreadable = yes",
            "    access based share enum = yes",
            "    acl_xattr:ignore system acls = no",
            "    inherit permissions = no",
            "    inherit acls = no",
            "    create mask = 0600",
            "    force create mode = 0600",
            "    directory mask = 0700",
            "    force directory mode = 0700",
        ])
    else:
        lines.extend([
            f"    path = {spec.path}",
            f"    read only = {ro}",
            "    browseable = yes",
            "    guest ok = no",
            f'    valid users = @"{spec.group}"',
            "    acl_xattr:ignore system acls = no",
            "    inherit permissions = yes",
            "    create mask = 0664",
            "    force create mode = 0660",
            "    directory mask = 2775",
            "    force directory mode = 2770",
        ])
    return "\n".join(lines) + "\n"


def _write_atomic(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _resolve_ad_group_gid(group: str) -> int | None:
    res = subprocess.run(
        ["wbinfo", f"--group-info={group}"],
        capture_output=True, text=True, check=False, timeout=5,
    )
    if res.returncode == 0:
        parts = res.stdout.strip().split(":")
        if len(parts) >= 3 and parts[2].isdigit():
            return int(parts[2])
    return None


def _resolve_ad_group_sid(group: str) -> str | None:
    res = subprocess.run(
        ["wbinfo", "--name-to-sid", group],
        capture_output=True, text=True, check=False, timeout=5,
    )
    if res.returncode == 0:
        tok = res.stdout.strip().split()[0] if res.stdout.strip() else ""
        if tok.startswith("S-1-5-"):
            return tok
    return None


def _resolve_uid_to_sid(uid: int) -> str | None:
    res = subprocess.run(
        ["wbinfo", f"--uid-to-sid={uid}"],
        capture_output=True, text=True, check=False, timeout=5,
    )
    if res.returncode == 0:
        tok = res.stdout.strip().split()[0] if res.stdout.strip() else ""
        if tok.startswith("S-1-5-"):
            return tok
    return None


def _strip_group_other_perms_recursive(root: Path) -> int:
    """Clear group/other rwx bits on every existing entry inside a per-user directory."""
    changed = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        for p in [dp, *(dp / d for d in dirnames), *(dp / f for f in filenames)]:
            try:
                if p.is_symlink():
                    continue
                st = p.lstat()
                new_mode = st.st_mode & 0o700
                if p.is_dir() and (new_mode & 0o700) == 0:
                    new_mode = 0o700
                if (st.st_mode & 0o7777) != new_mode:
                    os.chmod(p, new_mode)
                    changed += 1
            except OSError:
                continue
    return changed


def apply_share_permissions(path: Path, *, mode: str, group: str) -> dict[str, Any]:
    """Apply consistent POSIX + default ACL + inheritable NTACL on a Samba AD DC share dir.

    Modes:
      - ``ro`` / ``rw``: collaborative group share with OICI + POSIX default ACL inheritance.
      - ``per-user``: CREATOR-OWNER isolation (sticky root ``1730`` traverse/create-only,
        zero ``group:users`` read/list or default ACLs, ``CO`` inherit-only Full Control).
    """
    clean_mode = normalize_share_mode(mode)
    path.mkdir(parents=True, exist_ok=True)
    info: dict[str, Any] = {
        "mode": clean_mode,
        "gid": None,
        "sid": None,
        "ntacl_applied": False,
        "posix_acl_applied": False,
    }
    gid = _resolve_ad_group_gid(group)
    sid = _resolve_ad_group_sid(group)
    info["gid"] = gid
    info["sid"] = sid

    if clean_mode == "per-user":
        # Remove any stale collaborative ACLs/default ACLs first.
        if shutil.which("setfacl"):
            subprocess.run(
                ["setfacl", "-b", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=8,
            )
        if gid is not None:
            if os.geteuid() == 0:
                try:
                    os.chown(path, 0, gid)
                except OSError:
                    pass
            # Sticky bit + group traverse/create-subdir only (NO read/list bit).
            os.chmod(path, 0o1730)
            if shutil.which("setfacl"):
                # Ensure Domain Admins can manage root if resolvable; never add Domain Users default ACLs.
                da_gid = _resolve_ad_group_gid("Domain Admins")
                acl_spec = f"g:{gid}:wx"
                if da_gid is not None:
                    acl_spec = f"{acl_spec},g:{da_gid}:rwx"
                r_acl = subprocess.run(
                    ["setfacl", "-m", acl_spec, str(path)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=8,
                )
                info["posix_acl_applied"] = r_acl.returncode == 0
        else:
            # Fail closed if AD group cannot be resolved.
            os.chmod(path, 0o1700)

        if sid and shutil.which("samba-tool"):
            # Windows Creator-Owner semantics:
            # - Local Admin & Domain Admins: Full Control (this folder, subfolders, files)
            # - Creator Owner (CO): Full Control (subfolders and files ONLY)
            # - Target AD group: SYNCHRONIZE | FILE_TRAVERSE | FILE_ADD_SUBDIRECTORY (0x100024) on THIS folder only
            #   (cannot list other users' folders, cannot read/write/delete them, cannot drop loose files in root)
            sddl = f"O:LAG:DAD:(A;OICI;FA;;;LA)(A;OICI;FA;;;DA)(A;OICIIO;FA;;;CO)(A;;0x100024;;;{sid})"
            r_nt = subprocess.run(
                ["samba-tool", "ntacl", "set", sddl, str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=8,
            )
            info["ntacl_applied"] = r_nt.returncode == 0
        return info

    is_rw = clean_mode == "rw"
    os.chmod(path, 0o2775 if is_rw else 0o0755)
    if gid is not None:
        if os.geteuid() == 0:
            try:
                os.chown(path, 0, gid)
            except OSError:
                pass
        if shutil.which("setfacl"):
            perm = "rwx" if is_rw else "r-x"
            r_acl = subprocess.run(
                ["setfacl", "-m", f"g:{gid}:{perm},d:g:{gid}:{perm}", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=8,
            )
            info["posix_acl_applied"] = r_acl.returncode == 0

    if sid and shutil.which("samba-tool"):
        # Inheritable (OICI) NTACL: Local Admin Full Access + Target AD Group Full Access (rw) or Read/Execute (ro)
        grp_rights = "FA" if is_rw else "0x1200a9"
        sddl = f"O:LAG:{sid}D:(A;OICI;FA;;;LA)(A;OICI;{grp_rights};;;{sid})"
        r_nt = subprocess.run(
            ["samba-tool", "ntacl", "set", sddl, str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=8,
        )
        info["ntacl_applied"] = r_nt.returncode == 0
    return info


class SambaShareStore:
    def __init__(
        self,
        shares_d: str | Path = "/etc/samba/shares.d",
        shares_conf: str | Path = "/etc/samba/shares.conf",
        data_root: str | Path = "/srv/samba/shares",
    ) -> None:
        self.shares_d = Path(shares_d)
        self.shares_conf = Path(shares_conf)
        self.data_root = Path(data_root)

    def rebuild_include(self) -> Path:
        self.shares_d.mkdir(parents=True, exist_ok=True)
        chunks = [
            "# Auto-generated from /etc/samba/shares.d/*.conf by linux-ad-gpo-share.",
            "# Do not edit directly; run 'linux-ad-gpo-share rebuild'.",
            "",
        ]
        for conf_file in sorted(self.shares_d.glob("*.conf")):
            if conf_file.is_file():
                chunks.append(conf_file.read_text(encoding="utf-8", errors="replace").rstrip())
                chunks.append("")
        _write_atomic(self.shares_conf, "\n".join(chunks), mode=0o644)
        return self.shares_conf

    def reload_samba(self) -> bool:
        if not shutil.which("smbcontrol"):
            return False
        res = subprocess.run(
            ["smbcontrol", "all", "reload-config"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=8,
        )
        return res.returncode == 0

    def list_shares(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.shares_d.is_dir():
            return out
        for conf_file in sorted(self.shares_d.glob("*.conf")):
            cp = configparser.RawConfigParser(interpolation=None, strict=False)
            try:
                cp.read(conf_file, encoding="utf-8")
            except Exception:
                continue
            for sec in cp.sections():
                if sec.strip().lower() in RESERVED_SHARES:
                    continue
                ro_raw = cp.get(sec, "read only", fallback="yes").strip().lower()
                force_dir = cp.get(sec, "force directory mode", fallback="").strip()
                hide_unreadable = cp.get(sec, "hide unreadable", fallback="no").strip().lower()
                if force_dir == "0700" and hide_unreadable in ("yes", "true", "1", "on"):
                    mode = "per-user"
                else:
                    mode = "ro" if ro_raw in ("yes", "true", "1", "on") else "rw"
                out.append({
                    "name": sec.strip(),
                    "path": cp.get(sec, "path", fallback="").strip(),
                    "mode": mode,
                    "valid_users": cp.get(sec, "valid users", fallback="").strip(),
                    "comment": cp.get(sec, "comment", fallback="").strip(),
                    "file": str(conf_file),
                })
        return out

    def add_share(
        self,
        raw_name: str,
        *,
        mode: str = "rw",
        group: str = "Domain Users",
        comment: str = "",
        apply_acls: bool = True,
        reload_smb: bool = True,
    ) -> dict[str, Any]:
        name = validate_share_name(raw_name)
        clean_mode = normalize_share_mode(mode)
        clean_group = sanitize_group_name(group)
        clean_comment = sanitize_comment(comment)

        target_dir = (self.data_root / name).resolve()
        root_resolved = self.data_root.resolve()
        if target_dir.parent != root_resolved:
            raise ValueError("Share path escapes data root")
        target_dir.mkdir(parents=True, exist_ok=True)

        acl_info: dict[str, Any] = {}
        if apply_acls:
            acl_info = apply_share_permissions(target_dir, mode=clean_mode, group=clean_group)

        spec = ShareSpec(
            name=name,
            path=str(target_dir),
            mode=clean_mode,
            group=clean_group,
            comment=clean_comment,
        )
        conf_file = self.shares_d / f"{name}.conf"
        _write_atomic(conf_file, render_share_stanza(spec), mode=0o644)
        self.rebuild_include()
        reloaded = self.reload_samba() if reload_smb else False
        return {
            "ok": True,
            "name": name,
            "path": str(target_dir),
            "mode": clean_mode,
            "group": clean_group,
            "file": str(conf_file),
            "acls": acl_info,
            "reloaded": reloaded,
        }

    def remove_share(
        self,
        raw_name: str,
        *,
        delete_data: bool = False,
        reload_smb: bool = True,
    ) -> dict[str, Any]:
        name = validate_share_name(raw_name)
        conf_file = self.shares_d / f"{name}.conf"
        existed = conf_file.is_file()
        conf_file.unlink(missing_ok=True)
        self.rebuild_include()
        data_deleted = False
        if delete_data:
            target_dir = (self.data_root / name).resolve()
            if target_dir.parent == self.data_root.resolve() and target_dir.is_dir():
                shutil.rmtree(target_dir)
                data_deleted = True
        reloaded = self.reload_samba() if reload_smb else False
        return {
            "ok": True,
            "name": name,
            "removed": existed,
            "data_deleted": data_deleted,
            "reloaded": reloaded,
        }

    def harden_per_user_share(
        self,
        raw_name: str,
        *,
        group: str | None = None,
        comment: str | None = None,
        apply_acls: bool = True,
        reload_smb: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Migrate an existing share (e.g. legacy ``[Users]`` created with ``--mode rw``) to ``per-user`` isolation.

        Strips inherited ``group:users:rwx`` / ``default:group:users:rwx`` ACLs from the root and every
        existing user subdirectory, sets root to sticky traverse/create-only (``1730``), locks each
        user subdirectory and its contents to owner-only (``0700``/``0600``), rewrites the drop-in
        stanza with ``hide unreadable = yes`` + ``inherit permissions = no``, and reloads Samba.
        """
        name = validate_share_name(raw_name)
        conf_file = self.shares_d / f"{name}.conf"
        target_dir = (self.data_root / name).resolve()
        if target_dir.parent != self.data_root.resolve():
            raise ValueError("Share path escapes data root")
        if not target_dir.is_dir():
            raise ValueError(f"Share directory does not exist: {target_dir}")

        existing_group = "Domain Users"
        existing_comment = ""
        if conf_file.is_file():
            cp = configparser.RawConfigParser(interpolation=None, strict=False)
            cp.read(conf_file, encoding="utf-8")
            for sec in cp.sections():
                if sec.strip().lower() == name.lower():
                    vu = cp.get(sec, "valid users", fallback="").strip()
                    m_grp = re.search(r'@"([^"]+)"', vu)
                    if m_grp:
                        existing_group = m_grp.group(1)
                    existing_comment = cp.get(sec, "comment", fallback="").strip()
                    break

        clean_group = sanitize_group_name(group if group is not None else existing_group)
        clean_comment = sanitize_comment(comment if comment is not None else existing_comment)

        subdirs = sorted(p for p in target_dir.iterdir() if p.is_dir() and not p.is_symlink())
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "name": name,
                "path": str(target_dir),
                "group": clean_group,
                "subdirs": [p.name for p in subdirs],
            }

        acl_info: dict[str, Any] = {}
        if apply_acls:
            acl_info = apply_share_permissions(target_dir, mode="per-user", group=clean_group)

        hardened: list[dict[str, Any]] = []
        da_gid = _resolve_ad_group_gid("Domain Admins") if apply_acls else None
        for sub in subdirs:
            st = sub.lstat()
            owner_uid = st.st_uid
            entry: dict[str, Any] = {"name": sub.name, "uid": owner_uid, "chmod_changed": 0, "ntacl_applied": False}
            if apply_acls and shutil.which("setfacl"):
                subprocess.run(
                    ["setfacl", "-bR", str(sub)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=30,
                )
            if os.geteuid() == 0:
                try:
                    os.chown(sub, owner_uid, 0)
                except OSError:
                    pass
            entry["chmod_changed"] = _strip_group_other_perms_recursive(sub)
            os.chmod(sub, 0o700)

            if apply_acls and da_gid is not None and shutil.which("setfacl"):
                subprocess.run(
                    ["setfacl", "-m", f"g:{da_gid}:rwx,d:g:{da_gid}:rwx", str(sub)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=15,
                )
            if apply_acls and shutil.which("samba-tool"):
                owner_sid = _resolve_uid_to_sid(owner_uid) if owner_uid != 0 else None
                if owner_sid:
                    sddl = f"O:{owner_sid}G:DAD:(A;OICI;FA;;;{owner_sid})(A;OICI;FA;;;LA)(A;OICI;FA;;;DA)"
                    r_nt = subprocess.run(
                        ["samba-tool", "ntacl", "set", sddl, str(sub)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=15,
                    )
                    entry["ntacl_applied"] = r_nt.returncode == 0
            hardened.append(entry)

        spec = ShareSpec(
            name=name,
            path=str(target_dir),
            mode="per-user",
            group=clean_group,
            comment=clean_comment,
        )
        _write_atomic(conf_file, render_share_stanza(spec), mode=0o644)
        self.rebuild_include()
        reloaded = self.reload_samba() if reload_smb else False
        return {
            "ok": True,
            "name": name,
            "path": str(target_dir),
            "mode": "per-user",
            "group": clean_group,
            "file": str(conf_file),
            "root_acls": acl_info,
            "subdirs_hardened": hardened,
            "reloaded": reloaded,
        }
