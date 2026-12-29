#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Thin root-executed Cockpit backend for Server Ops & DR (wraps existing CLI scripts)."""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

BACKUP_BIN = "/usr/local/bin/linux-ad-gpo-backup"
RESTORE_BIN = "/usr/local/bin/linux-ad-gpo-restore"
REPLICA_BIN = "/usr/local/bin/linux-ad-gpo-add-replica"
FILESRV_BIN = "/usr/local/bin/linux-ad-gpo-add-fileserver"
BACKUP_DIR = Path("/var/backups/linux-ad-gpo")
SERVER_CONF = Path("/etc/linux-ad-gpo/server.conf")

IP_RE = re.compile(r"^[0-9]{1,3}(\.[0-9]{1,3}){3}$")
HOST_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,31}$")
USER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
SNAP_RE = re.compile(r"^dc-backup-[A-Za-z0-9._-]+\.tar\.gz(\.enc)?$")


def _human_size(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{n} B"


def _emit(payload: dict, code: int = 0) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return code


def _read_dc_role(conf_path: Path = SERVER_CONF) -> str:
    if not conf_path.is_file():
        return "primary"
    for line in conf_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r'^\s*DC_ROLE\s*=\s*"?([a-zA-Z0-9_-]+)"?', line)
        if m:
            return m.group(1).lower()
    return "primary"


def _set_dc_role_primary(conf_path: Path = SERVER_CONF) -> None:
    if not conf_path.is_file():
        return
    txt = conf_path.read_text(encoding="utf-8", errors="replace")
    if re.search(r"^\s*DC_ROLE\s*=", txt, flags=re.MULTILINE):
        txt = re.sub(r"^\s*DC_ROLE\s*=.*$", 'DC_ROLE="primary"', txt, flags=re.MULTILINE)
    else:
        txt = txt.rstrip() + '\nDC_ROLE="primary"\n'
    conf_path.write_text(txt, encoding="utf-8")


def cmd_status() -> int:
    timer_active = subprocess.run(
        ["systemctl", "is-active", "--quiet", "linux-ad-gpo-backup.timer"],
        check=False,
    ).returncode == 0
    api_active = subprocess.run(
        ["systemctl", "is-active", "--quiet", "linux-ad-gpo-api.service"],
        check=False,
    ).returncode == 0
    snapshots = []
    if BACKUP_DIR.is_dir():
        for p in sorted(BACKUP_DIR.glob("dc-backup-*.tar.gz*"), key=lambda x: x.stat().st_mtime, reverse=True):
            if not p.is_file() or not SNAP_RE.match(p.name):
                continue
            st = p.stat()
            snapshots.append({
                "name": p.name,
                "size": _human_size(st.st_size),
                "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    return _emit({
        "ok": True,
        "dc_role": _read_dc_role(),
        "api_active": api_active,
        "timer_active": timer_active,
        "snapshots": snapshots,
    })


def cmd_promote() -> int:
    out_parts: list[str] = []
    seize = subprocess.run(
        ["samba-tool", "fsmo", "seize", "--force"],
        capture_output=True, text=True, timeout=120, check=False,
    )
    out_parts.append((seize.stdout or "") + ("\n" + seize.stderr if seize.stderr else ""))
    if seize.returncode != 0:
        return _emit({"ok": False, "returncode": seize.returncode, "output": "\n".join(out_parts).strip()}, 1)
    subprocess.run(["systemctl", "disable", "--now", "linux-ad-gpo-sysvol-sync.timer"], check=False)
    api = subprocess.run(
        ["systemctl", "enable", "--now", "linux-ad-gpo-api.service"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    out_parts.append((api.stdout or "") + ("\n" + api.stderr if api.stderr else ""))
    if api.returncode == 0:
        _set_dc_role_primary()
    return _emit(
        {"ok": api.returncode == 0, "returncode": api.returncode, "output": "\n".join(p.strip() for p in out_parts if p.strip())},
        0 if api.returncode == 0 else 1,
    )


def cmd_run(cmd: list[str], *, env_extra: dict[str, str] | None = None, timeout: int = 600) -> int:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    res = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, check=False)
    out = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
    return _emit({"ok": res.returncode == 0, "returncode": res.returncode, "output": out.strip()}, 0 if res.returncode == 0 else 1)


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "status":
        return cmd_status()
    if action == "backup":
        return cmd_run([BACKUP_BIN], timeout=300)
    if action == "promote":
        return cmd_promote()
    if action == "timer":
        mode = sys.argv[2] if len(sys.argv) > 2 else "on"
        flag = "--install-timer" if mode == "on" else "--uninstall-timer"
        return cmd_run([BACKUP_BIN, flag], timeout=30)
    if action == "inspect":
        name = sys.argv[2] if len(sys.argv) > 2 else ""
        if not SNAP_RE.match(name):
            return _emit({"ok": False, "output": "invalid_snapshot_name"}, 1)
        path = BACKUP_DIR / name
        if not path.is_file():
            return _emit({"ok": False, "output": "snapshot_not_found"}, 1)
        return cmd_run([RESTORE_BIN, str(path), "--inspect"], timeout=60)
    if action == "provision":
        raw = sys.stdin.read()
        data = json.loads(raw or "{}")
        role = str(data.get("role") or "replica").strip().lower()
        ip = str(data.get("ip") or "").strip()
        host = str(data.get("hostname") or "").strip()
        dc2 = str(data.get("dc2") or "").strip()
        ssh_user = str(data.get("ssh_user") or "admin").strip()
        ad_user = str(data.get("ad_user") or "Administrator").strip()
        ssh_pass = str(data.get("ssh_pass") or "")
        ad_pass = str(data.get("ad_pass") or "")
        dry_run = bool(data.get("dry_run", False))
        copy_shares = bool(data.get("copy_shares", False))

        if not IP_RE.match(ip) or not HOST_RE.match(host) or not USER_RE.match(ssh_user) or not USER_RE.match(ad_user):
            return _emit({"ok": False, "output": "Invalid IP, hostname, or user name."}, 1)
        if dc2 and not IP_RE.match(dc2):
            return _emit({"ok": False, "output": "Invalid secondary DC IP."}, 1)
        if not dry_run and not ad_pass:
            return _emit({"ok": False, "output": "AD password is required."}, 1)

        if role == "fileserver":
            cmd = [FILESRV_BIN, "--host", ip, "--hostname", host, "--ssh-user", ssh_user, "--ad-user", ad_user]
            if dc2:
                cmd.extend(["--dc2", dc2])
            if copy_shares:
                cmd.append("--copy-shares")
        else:
            cmd = [REPLICA_BIN, "--host", ip, "--hostname", host, "--ssh-user", ssh_user, "--ad-user", ad_user]
        if dry_run:
            cmd.append("--dry-run")

        return cmd_run(cmd, env_extra={"SSH_PASS": ssh_pass, "AD_PASS": ad_pass}, timeout=900)

    return _emit({"ok": False, "output": f"Unknown action: {action}"}, 1)


if __name__ == "__main__":
    raise SystemExit(main())
