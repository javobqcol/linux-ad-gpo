#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Thin root-executed Cockpit backend for Server Ops & DR (wraps existing CLI scripts)."""

from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

BACKUP_BIN = "/usr/local/bin/linux-ad-gpo-backup"
RESTORE_BIN = "/usr/local/bin/linux-ad-gpo-restore"
REPLICA_BIN = "/usr/local/bin/linux-ad-gpo-add-replica"
FILESRV_BIN = "/usr/local/bin/linux-ad-gpo-add-fileserver"
BACKUP_DIR = Path("/var/backups/linux-ad-gpo")
SERVER_CONF = Path("/etc/linux-ad-gpo/server.conf")
SAM_LDB = Path("/var/lib/samba/private/sam.ldb")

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


def _read_server_conf_kv(conf_path: Path = SERVER_CONF) -> dict[str, str]:
    kv: dict[str, str] = {}
    if not conf_path.is_file():
        return kv
    for line in conf_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r'^\s*([A-Z0-9_]+)\s*=\s*"?([^"\n]*)"?\s*$', line)
        if m:
            kv[m.group(1)] = m.group(2).strip()
    return kv


def _parse_ldif_computers(ldif_text: str) -> list[dict[str, str]]:
    """Parse unfolded ldbsearch LDIF entries for computer objects."""
    entries: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    last_key = ""
    for raw in ldif_text.splitlines():
        if raw.startswith("#") or raw.startswith("ref:"):
            continue
        if not raw.strip():
            if cur.get("cn"):
                entries.append(cur)
            cur = {}
            last_key = ""
            continue
        if raw.startswith(" ") and last_key:
            cur[last_key] = cur.get(last_key, "") + raw[1:]
            continue
        if ":" in raw:
            k, v = raw.split(":", 1)
            k = k.strip()
            v = v.lstrip(": ").strip()
            cur[k] = v
            last_key = k
    if cur.get("cn"):
        entries.append(cur)
    return entries


def _tcp_open(host: str, port: int, timeout: float = 0.6) -> bool:
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _resolve_ip(fqdn: str, fallback: str = "") -> str:
    if not fqdn:
        return fallback
    try:
        return socket.gethostbyname(fqdn)
    except OSError:
        return fallback


def _get_fsmo_pdc_host() -> str:
    res = subprocess.run(["samba-tool", "fsmo", "show"], capture_output=True, text=True, timeout=8, check=False)
    if res.returncode != 0:
        return ""
    m = re.search(r"PdcEmulationMasterRole\s+owner:\s*CN=NTDS Settings,CN=([^,]+),", res.stdout, flags=re.IGNORECASE)
    return m.group(1).strip().upper() if m else ""


INVENTORY_DIR = Path("/var/lib/linux-ad-gpo/inventory")


def _known_workstation_hosts() -> set[str]:
    if not INVENTORY_DIR.is_dir():
        return set()
    return {p.stem.upper() for p in INVENTORY_DIR.glob("*.json") if p.is_file()}


def _is_fileserver_entry(entry: dict[str, str], workstation_hosts: set[str] | None = None) -> bool:
    dn = entry.get("distinguishedName", "").lower()
    cn = entry.get("cn", "").lower()
    os_name = entry.get("operatingSystem", "").lower()
    if "ou=domain controllers" in dn:
        return False
    if "ou=workstations" in dn:
        return False
    if workstation_hosts and cn.upper() in workstation_hosts:
        return False
    if any(w in os_name for w in ("windows 10", "windows 11", "ubuntu", "fedora", "arch", "opensuse", "kubuntu", "manjaro")):
        return False
    # Require a positive server signal (server OU, server hostname prefix, or Samba/Server OS).
    # Never assume arbitrary computers in CN=Computers with empty operatingSystem are file servers.
    if any(ou in dn for ou in ("ou=servers", "ou=file servers", "ou=fileservers")):
        return True
    if re.match(r"^(fs|file|files|nas|srv|share|smb)", cn) or "samba" in os_name or "server" in os_name:
        return True
    return False


def cmd_topology() -> int:
    conf = _read_server_conf_kv()
    domain = conf.get("DOMAIN", "")
    local_host = conf.get("DC_HOSTNAME", socket.gethostname().split(".")[0]).upper()
    local_ip = conf.get("SERVER_IP", "")
    local_role = conf.get("DC_ROLE", "primary").lower()
    pdc_host = _get_fsmo_pdc_host() or (local_host if local_role == "primary" else "")

    nodes: list[dict] = []
    workstation_count = 0
    workstation_hosts = _known_workstation_hosts()

    if SAM_LDB.is_file():
        res = subprocess.run(
            [
                "ldbsearch", "-H", str(SAM_LDB),
                "(objectClass=computer)",
                "cn", "dNSHostName", "operatingSystem", "userAccountControl", "distinguishedName",
            ],
            capture_output=True, text=True, timeout=10, check=False,
        )
        entries = _parse_ldif_computers(res.stdout) if res.returncode == 0 else []
    else:
        entries = []

    if not entries:
        fqdn = f"{local_host.lower()}.{domain}" if domain else local_host.lower()
        nodes.append({
            "name": local_host.lower(),
            "fqdn": fqdn,
            "ip": local_ip or "127.0.0.1",
            "role": "dc_primary" if local_role == "primary" else "dc_replica",
            "is_local": True,
            "ports_to_check": [389, 53, 9090, 8760],
        })
    else:
        for ent in entries:
            cn = ent.get("cn", "").strip()
            cn_up = cn.upper()
            dn = ent.get("distinguishedName", "").lower()
            fqdn = ent.get("dNSHostName", "").strip() or (f"{cn.lower()}.{domain}" if domain else cn.lower())
            try:
                uac = int(ent.get("userAccountControl", "0"))
            except ValueError:
                uac = 0
            is_dc = bool(uac & 8192) or ("ou=domain controllers" in dn)
            if is_dc:
                ip = local_ip if cn_up == local_host and local_ip else _resolve_ip(fqdn)
                role = "dc_primary" if (pdc_host and cn_up == pdc_host) or (not pdc_host and cn_up == local_host and local_role == "primary") else "dc_replica"
                nodes.append({
                    "name": cn.lower(),
                    "fqdn": fqdn,
                    "ip": ip,
                    "role": role,
                    "is_local": cn_up == local_host,
                    "ports_to_check": [389, 53, 9090, 8760],
                })
            elif _is_fileserver_entry(ent, workstation_hosts=workstation_hosts):
                ip = _resolve_ip(fqdn)
                nodes.append({
                    "name": cn.lower(),
                    "fqdn": fqdn,
                    "ip": ip,
                    "role": "fileserver",
                    "is_local": False,
                    "ports_to_check": [445, 22],
                })
            else:
                workstation_count += 1

    # Probe all host:port checks concurrently for snappy UI refresh
    probe_jobs: list[tuple[int, int, str]] = []
    for idx, n in enumerate(nodes):
        target = "127.0.0.1" if n["is_local"] else n["ip"]
        for port in n["ports_to_check"]:
            probe_jobs.append((idx, port, target))

    results: dict[tuple[int, int], bool] = {}
    if probe_jobs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(probe_jobs))) as ex:
            futs = {ex.submit(_tcp_open, target, port): (idx, port) for idx, port, target in probe_jobs}
            for fut in concurrent.futures.as_completed(futs):
                results[futs[fut]] = fut.result()

    out_nodes = []
    for idx, n in enumerate(nodes):
        svcs = {}
        if n["role"].startswith("dc_"):
            svcs = {
                "ldap": results.get((idx, 389), False),
                "dns": results.get((idx, 53), False),
                "cockpit": results.get((idx, 9090), False),
                "api": results.get((idx, 8760), False),
            }
            core_ok = svcs["ldap"] and svcs["dns"]
            all_ok = core_ok and svcs["cockpit"] and (svcs["api"] if n["role"] == "dc_primary" else True)
            status = "online" if all_ok else ("degraded" if core_ok else "offline")
        else:
            svcs = {
                "smb": results.get((idx, 445), False),
                "ssh": results.get((idx, 22), False),
            }
            status = "online" if svcs["smb"] else ("degraded" if svcs["ssh"] else "offline")

        out_nodes.append({
            "name": n["name"],
            "fqdn": n["fqdn"],
            "ip": n["ip"],
            "role": n["role"],
            "is_local": n["is_local"],
            "status": status,
            "services": svcs,
        })

    role_order = {"dc_primary": 0, "dc_replica": 1, "fileserver": 2}
    out_nodes.sort(key=lambda x: (role_order.get(x["role"], 9), x["name"]))
    return _emit({
        "ok": True,
        "domain": domain,
        "workstation_count": workstation_count,
        "nodes": out_nodes,
        "checked_at": datetime.datetime.now().strftime("%H:%M:%S"),
    })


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
    if action == "topology":
        return cmd_topology()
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
