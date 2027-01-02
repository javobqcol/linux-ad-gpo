#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backend for the 'client-deploy' Cockpit plugin (R-22).

Thin UI wrapper over /opt/linux-ad-gpo/client/deploy.sh (zero duplicated install logic):
- Cross-checks /var/lib/linux-ad-gpo/inventory/*.json & AD computers against latest AGENT_VERSION.
- Probes live workstations over SSH to detect agent installation/version & AD join status.
- Streams client/deploy.sh execution live while passing SSH/AD secrets strictly via ephemeral
  stdin/environment variables (never persisted on disk, never placed in CLI argv).
"""

from __future__ import annotations

import concurrent.futures
import importlib.util
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_CORE_BACKEND_CANDS = [
    _HERE.parent / "plasma-gpo" / "backend.py",
    Path("/usr/share/cockpit/plasma-gpo/backend.py"),
]


def _load_core_backend():
    for cand in _CORE_BACKEND_CANDS:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("plasma_gpo_core_deploy", cand)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise RuntimeError("plasma-gpo backend.py not found")


CORE = _load_core_backend()
APP_ROOT = Path(os.environ.get("LINUX_AD_GPO_APP_ROOT", "/opt/linux-ad-gpo"))
CLIENT_DIR_CANDS = [
    APP_ROOT / "client",
    _HERE.parents[2] / "client",
]
DC_SSH_KEY = Path(os.environ.get("LINUX_AD_GPO_SSH_KEY", "/root/.ssh/linux_ad_gpo_ed25519"))
KNOWN_HOSTS_FILE = Path(os.environ.get("LINUX_AD_GPO_KNOWN_HOSTS", "/root/.ssh/known_hosts"))
DEPLOY_SVC_USER = "linux-ad-gpo-deploy"
EXTENSIONS_DIR = Path(os.environ.get("LINUX_AD_GPO_EXTENSIONS_DIR", "/etc/linux-ad-gpo/extensions.d"))
OPT_ROOT = Path(os.environ.get("LINUX_AD_GPO_OPT_ROOT", "/opt"))
EXT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")

VALID_TASKS: tuple[str, ...] = ("ad-join", "base", "agent", "upgrade", "ssh-key", "reboot", "poweroff")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
OU_RE = re.compile(r"^[A-Za-z0-9,=._ -]{1,160}$")

# Passed over stdin to `ssh ... "python3 -"` so zero remote shell quoting/escaping is required (R-25).
PROBE_REMOTE_PY = r'''
import json, re, shutil, socket, subprocess
from pathlib import Path

osr = Path("/etc/os-release").read_text(errors="ignore") if Path("/etc/os-release").is_file() else ""
m_os = re.search(r'^PRETTY_NAME="?([^\n"]+)"?', osr, re.M)
init_p = Path("/usr/local/lib/linux-ad-gpo/agent/__init__.py")
m_v = (
    re.search(r'AGENT_VERSION\s*=\s*["\']([^"\']+)["\']', init_p.read_text(errors="ignore"))
    if init_p.is_file()
    else None
)
_sha = ""
if init_p.parent.is_dir():
    import hashlib
    _h = hashlib.sha256()
    for _fp in sorted(init_p.parent.glob("*.py")):
        try:
            _h.update(_fp.name.encode("utf-8") + b"\0" + _fp.read_bytes() + b"\0")
        except OSError:
            pass
    _sha = _h.hexdigest()[:12]
tmr = (
    subprocess.run(["systemctl", "is-active", "linux-ad-gpo-sync.timer"], capture_output=True, text=True).stdout.strip()
    if shutil.which("systemctl")
    else ""
)
joined = bool(
    shutil.which("net")
    and subprocess.run(["net", "ads", "testjoin"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
)
if not joined and Path("/etc/krb5.keytab").exists() and shutil.which("systemctl"):
    joined = subprocess.run(["systemctl", "is-active", "sssd.service"], capture_output=True, text=True).stdout.strip() == "active"
print(json.dumps({
    "hostname": socket.gethostname(),
    "distro": m_os.group(1) if m_os else "linux",
    "installed": init_p.is_file(),
    "agent_version": m_v.group(1) if m_v else "",
    "agent_sha256": _sha,
    "timer": tmr,
    "ad_joined": joined,
}))
'''.lstrip()


def locate_client_dir() -> Path | None:
    for cand in CLIENT_DIR_CANDS:
        if (cand / "deploy.sh").is_file():
            return cand
    return None


def read_latest_agent_version(client_dir: Path | None = None) -> str:
    cdir = client_dir or locate_client_dir()
    if not cdir:
        return "unknown"
    init_py = cdir / "agent" / "__init__.py"
    if not init_py.is_file():
        return "unknown"
    m = re.search(r'AGENT_VERSION\s*=\s*["\']([^"\']+)["\']', init_py.read_text(encoding="utf-8", errors="ignore"))
    return m.group(1).strip() if m else "unknown"


def read_latest_agent_sha256(client_dir: Path | None = None) -> str:
    cdir = client_dir or locate_client_dir()
    if not cdir:
        return ""
    adir = cdir / "agent"
    if not adir.is_dir():
        return ""
    h = hashlib.sha256()
    for p in sorted(adir.glob("*.py")):
        try:
            h.update(p.name.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
        except OSError:
            continue
    return h.hexdigest()[:12]


def classify_agent_status(
    installed_version: str | None,
    latest_version: str,
    installed_sha: str | None = None,
    latest_sha: str | None = None,
) -> str:
    inst = str(installed_version or "").strip()
    if not inst:
        return "not_installed"
    if latest_version and latest_version != "unknown" and inst != latest_version:
        return "outdated"
    isha = str(installed_sha or "").strip()
    lsha = str(latest_sha or "").strip()
    if lsha and isha and isha != lsha:
        return "outdated"
    if latest_version and latest_version != "unknown" and inst == latest_version:
        return "up_to_date"
    return "outdated"


def parse_host_list(raw_hosts: Any) -> list[str]:
    if isinstance(raw_hosts, list):
        tokens = [str(x).strip() for x in raw_hosts]
    else:
        tokens = re.split(r"[\s,;]+", str(raw_hosts or "").strip())
    clean: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if not tok:
            continue
        if not HOST_RE.match(tok):
            raise ValueError(f"Invalid target host or IP: '{tok}'")
        if tok.lower() not in seen:
            seen.add(tok.lower())
            clean.append(tok)
    if not clean:
        raise ValueError("At least one target hostname or IP is required.")
    return clean


def parse_tasks(raw_tasks: Any, *, allow_empty: bool = False) -> list[str]:
    if isinstance(raw_tasks, list):
        tokens = [str(x).strip().lower() for x in raw_tasks]
    else:
        tokens = [x.strip().lower() for x in str(raw_tasks or "").split(",")]
    clean = [t for t in tokens if t in VALID_TASKS]
    # Preserve order while deduplicating
    dedup = list(dict.fromkeys(clean))
    if not dedup and not allow_empty:
        raise ValueError("Select at least one deployment task.")
    return dedup


def discover_extension_deployers(
    *,
    extensions_dir: Path | None = None,
    opt_root: Path | None = None,
    require_root_owner: bool = True,
) -> list[dict[str, Any]]:
    """Discover Contract v1 extensions declaring a safe root-owned `client_deploy` hook."""
    ext_dir = extensions_dir or EXTENSIONS_DIR
    opt_base = (opt_root or OPT_ROOT).resolve()
    if not ext_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(ext_dir.glob("*.json")):
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        ext_id = str(data.get("id") or entry.stem).strip().lower()
        if not EXT_ID_RE.match(ext_id):
            continue
        cd = data.get("client_deploy")
        if not isinstance(cd, dict):
            continue
        raw_script = str(cd.get("script") or "").strip()
        if not raw_script:
            continue
        try:
            script_path = Path(raw_script).resolve()
            allowed_dir = (opt_base / ext_id).resolve()
            if allowed_dir not in script_path.parents or not script_path.is_file():
                continue
            st = script_path.stat()
            if require_root_owner and st.st_uid != 0:
                continue
            if not os.access(script_path, os.X_OK):
                continue
        except OSError:
            continue
        raw_lbl = cd.get("label")
        if isinstance(raw_lbl, dict):
            lbl_en = str(raw_lbl.get("en") or "").strip() or f"Install / Update {data.get('name') or ext_id}"
            lbl_es = str(raw_lbl.get("es") or lbl_en).strip()
            label = {"en": lbl_en, "es": lbl_es}
        else:
            lbl_s = str(raw_lbl or "").strip() or f"Install / Update {data.get('name') or ext_id}"
            label = {"en": lbl_s, "es": lbl_s}
        live_ver = read_latest_agent_version(script_path.parent)
        ext_ver = live_ver if (live_ver and live_ver != "unknown") else str(data.get("version") or "")
        out.append({
            "id": ext_id,
            "name": str(data.get("name") or ext_id),
            "version": ext_ver,
            "label": label,
            "script": str(script_path),
        })
    return out


def _detect_local_ipv4_networks() -> tuple[list[ipaddress.IPv4Network], set[str]]:
    """Detect local non-loopback IPv4 /24 scan ranges and local host IPs."""
    nets: list[ipaddress.IPv4Network] = []
    local_ips: set[str] = {"127.0.0.1"}
    try:
        out = subprocess.check_output(["ip", "-o", "-4", "addr", "show", "scope", "global"], text=True, stderr=subprocess.DEVNULL, timeout=3)
    except Exception:
        return nets, local_ips
    seen_nets: set[str] = set()
    for line in out.splitlines():
        m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if not m:
            continue
        ip_s, pfx = m.group(1), int(m.group(2))
        local_ips.add(ip_s)
        # Cap scan width to /24 around the local IP so large subnets stay fast (<1s)
        scan_pfx = max(pfx, 24)
        try:
            net = ipaddress.IPv4Interface(f"{ip_s}/{scan_pfx}").network
        except ValueError:
            continue
        key = str(net)
        if key not in seen_nets:
            seen_nets.add(key)
            nets.append(net)
    return nets, local_ips


def _avahi_ssh_map() -> dict[str, str]:
    """Optional best-effort IP -> hostname map from avahi-browse (if installed)."""
    if not shutil.which("avahi-browse"):
        return {}
    mapping: dict[str, str] = {}
    try:
        out = subprocess.check_output(
            ["avahi-browse", "-rtpk", "_ssh._tcp"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.5,
        )
    except Exception:
        return mapping
    for line in out.splitlines():
        if not line.startswith("=;"):
            continue
        parts = line.split(";")
        if len(parts) >= 8 and parts[2] == "IPv4":
            host, ip_s = parts[6].strip(), parts[7].strip()
            if ip_s and host:
                mapping[ip_s] = host
    return mapping


def _probe_tcp_ssh(ip_str: str, timeout: float = 0.35) -> tuple[str, str] | None:
    """Attempt quick TCP :22 connect and read SSH banner if open."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        if sock.connect_ex((ip_str, 22)) != 0:
            return None
        banner = ""
        try:
            sock.settimeout(0.35)
            raw = sock.recv(128)
            banner = raw.decode("utf-8", errors="ignore").splitlines()[0].strip() if raw else ""
        except OSError:
            pass
        return ip_str, banner
    except OSError:
        return None
    finally:
        sock.close()


def check_online_hosts(payload: dict[str, Any], *, probe_fn=None) -> dict[str, Any]:
    """Parallel TCP :22 reachability check for batch fleet updates (skips powered-off hosts)."""
    hosts = parse_host_list(payload.get("hosts"))
    prober = probe_fn or (lambda h: _probe_tcp_ssh(h, timeout=0.6))
    online: list[str] = []
    offline: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(hosts))) as pool:
        for h, res in zip(hosts, pool.map(prober, hosts)):
            if res is not None:
                online.append(h)
            else:
                offline.append(h)
    return {"ok": True, "online": online, "offline": offline}


def _detect_excluded_infra_ips() -> set[str]:
    """Return infrastructure IPs that should never appear as deploy targets (default gateways & AD DCs)."""
    excluded: set[str] = set()
    try:
        out = subprocess.check_output(["ip", "-4", "route", "show", "default"], text=True, stderr=subprocess.DEVNULL, timeout=3)
        for line in out.splitlines():
            parts = line.split()
            if "via" in parts:
                idx = parts.index("via")
                if idx + 1 < len(parts):
                    excluded.add(parts[idx + 1].strip())
    except Exception:
        pass
    try:
        conf_path = Path("/etc/linux-ad-gpo/server.conf")
        if conf_path.is_file():
            for raw in conf_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if line.startswith("SERVER_IP="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        excluded.add(val)
                elif line.startswith("DC_SERVERS="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    for tok in re.split(r"[\s,]+", val):
                        tok = tok.strip()
                        if not tok:
                            continue
                        try:
                            ipaddress.IPv4Address(tok)
                            excluded.add(tok)
                        except ValueError:
                            try:
                                excluded.add(socket.gethostbyname(tok))
                            except OSError:
                                pass
    except Exception:
        pass
    return excluded


def discover_lan_hosts(
    *,
    known_ips: dict[str, str] | None = None,
    networks: list[ipaddress.IPv4Network] | None = None,
    local_ips: set[str] | None = None,
    excluded_ips: set[str] | None = None,
    probe_fn=None,
) -> dict[str, Any]:
    """Fast on-demand LAN discovery (parallel TCP :22 + optional Avahi/rDNS enrichment, excluding DCs & gateways)."""
    if networks is None or local_ips is None:
        det_nets, det_local = _detect_local_ipv4_networks()
        networks = networks if networks is not None else det_nets
        local_ips = local_ips if local_ips is not None else det_local

    skip_ips = set(local_ips) | (set(excluded_ips) if excluded_ips is not None else _detect_excluded_infra_ips())

    if known_ips is None:
        known_ips = {}
        try:
            for item in CORE.read_inventory():
                ip_s = str(item.get("ip") or "").strip()
                h_s = str(item.get("host") or "").strip().upper()
                if ip_s and h_s:
                    known_ips[ip_s] = h_s
        except Exception:
            pass

    targets: list[str] = []
    for net in networks[:2]:
        for addr in net.hosts():
            ip_s = str(addr)
            if ip_s not in skip_ips:
                targets.append(ip_s)

    prober = probe_fn or _probe_tcp_ssh
    open_hosts: list[tuple[str, str]] = []
    if targets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
            for res in pool.map(prober, targets):
                if res is not None:
                    open_hosts.append(res)

    avahi_map = _avahi_ssh_map() if open_hosts else {}
    results: list[dict[str, Any]] = []
    for ip_s, banner in open_hosts:
        hname = avahi_map.get(ip_s, "")
        if not hname:
            try:
                hname = socket.gethostbyaddr(ip_s)[0]
            except OSError:
                hname = ""
        known_name = known_ips.get(ip_s, "")
        results.append({
            "ip": ip_s,
            "hostname": hname,
            "banner": banner[:80],
            "known": bool(known_name),
            "known_host": known_name,
        })

    # Unmanaged / new hosts FIRST, then numeric IP order
    results.sort(key=lambda r: (1 if r["known"] else 0, tuple(int(p) for p in r["ip"].split("."))))
    return {
        "ok": True,
        "subnets": [str(n) for n in networks[:2]],
        "hosts": results,
    }


def build_state() -> dict[str, Any]:
    cdir = locate_client_dir()
    latest = read_latest_agent_version(cdir)
    latest_sha = read_latest_agent_sha256(cdir)
    base_dn = CORE.get_base_dn()

    inv_map: dict[str, dict[str, Any]] = {}
    for item in CORE.read_inventory():
        h = str(item.get("host") or "").strip().upper()
        if h:
            inv_map[h] = item

    ad_computers: dict[str, dict[str, Any]] = {}
    for r in CORE.ldb_query("(&(objectCategory=computer)(objectClass=computer))", ["cn", "dn", "dNSHostName", "operatingSystem", "userAccountControl"], base_dn=base_dn):
        cn = (r.get("cn") or [""])[0].strip()
        dn = (r.get("dn") or [""])[0]
        if not cn or "ou=domain controllers" in dn.lower():
            continue
        try:
            uac = int((r.get("useraccountcontrol") or ["0"])[0])
        except ValueError:
            uac = 0
        ad_computers[cn.upper()] = {
            "host": cn.upper(),
            "dns_host": (r.get("dnshostname") or [""])[0],
            "os": (r.get("operatingsystem") or [""])[0],
            "ad_enabled": not bool(uac & 0x0002),
            "ou_rel": CORE.rel_dn(dn.split(",", 1)[1], base_dn) if "," in dn else "",
        }

    ous = []
    for r in CORE.ldb_query("(objectClass=organizationalUnit)", ["ou", "dn"], base_dn=base_dn):
        name = (r.get("ou") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if name and name.lower() != "domain controllers" and dn:
            ous.append(CORE.rel_dn(dn, base_dn))
    ous.sort(key=str.lower)

    all_hosts = sorted(set(inv_map.keys()) | set(ad_computers.keys()))
    fleet = []
    for h in all_hosts:
        inv = inv_map.get(h) or {}
        ad = ad_computers.get(h) or {}
        inst_ver = str(inv.get("agent_version") or "").strip()
        inst_sha = str(inv.get("agent_sha256") or "").strip()
        fleet.append({
            "host": h,
            "ip": inv.get("ip") or "",
            "dns_host": ad.get("dns_host") or "",
            "ou_rel": ad.get("ou_rel") or "",
            "distro": inv.get("distro") or ad.get("os") or "",
            "agent_version": inst_ver,
            "agent_sha256": inst_sha,
            "status": classify_agent_status(inst_ver, latest, inst_sha, latest_sha),
            "active_user": inv.get("active_user") or "",
            "reboot_required": bool(inv.get("reboot_required")),
            "updated_at": inv.get("updated_at") or inv.get("timestamp") or "",
            "ad_enabled": ad.get("ad_enabled"),
        })

    pub_key_path = Path(str(DC_SSH_KEY) + ".pub")
    pub_key = pub_key_path.read_text(encoding="utf-8", errors="ignore").strip() if pub_key_path.is_file() else ""

    return {
        "ok": True,
        "domain": CORE.DOMAIN,
        "latest_version": latest,
        "deploy_ready": bool(cdir),
        "client_dir": str(cdir) if cdir else "",
        "sshpass_installed": bool(shutil.which("sshpass")),
        "dc_ssh_key_ready": bool(DC_SSH_KEY.is_file() and pub_key),
        "dc_ssh_pubkey": pub_key,
        "ous": ous,
        "fleet": fleet,
        "extension_deployers": discover_extension_deployers(),
    }


def init_dc_ssh_key() -> dict[str, Any]:
    DC_SSH_KEY.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(DC_SSH_KEY.parent, 0o700)
    if not DC_SSH_KEY.is_file():
        res = subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", f"linux-ad-gpo@{CORE.DC_FQDN}", "-f", str(DC_SSH_KEY)],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if res.returncode != 0:
            return {"ok": False, "error": (res.stderr or res.stdout or "ssh-keygen failed").strip()}
        os.chmod(DC_SSH_KEY, 0o600)
    pub_path = Path(str(DC_SSH_KEY) + ".pub")
    if pub_path.is_file():
        os.chmod(pub_path, 0o644)
        return {"ok": True, "pubkey": pub_path.read_text(encoding="utf-8").strip()}
    return {"ok": False, "error": "Public key missing after ssh-keygen."}


def is_host_key_mismatch(text: str) -> bool:
    low = str(text or "").lower()
    return (
        "remote host identification has changed" in low
        or "host key verification failed" in low
    )


def forget_known_host(
    payload: dict[str, Any],
    *,
    known_hosts: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Remove a single host's stale SSH host key from the DC's known_hosts file (R-40)."""
    target = parse_host_list(payload.get("host"))[0]
    kh = known_hosts or KNOWN_HOSTS_FILE
    if not kh.is_file():
        return {"ok": True, "host": target, "removed": False, "message": f"No known_hosts file found at {kh}."}
    res = runner(
        ["ssh-keygen", "-f", str(kh), "-R", target],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    if res.returncode != 0:
        CORE.audit_record("ssh_forget_host_key", target, False, {"error": out[:200]})
        return {"ok": False, "error": out or f"ssh-keygen failed (exit {res.returncode})"}
    removed = "updated" in out.lower() or "found" in out.lower()
    CORE.audit_record("ssh_forget_host_key", target, True, {"removed": removed, "file": str(kh)})
    return {"ok": True, "host": target, "removed": removed, "output": out}


def probe_host(payload: dict[str, Any]) -> dict[str, Any]:
    """Probe a workstation over SSH (ephemeral password env or DC SSH key) without mutating anything."""
    hosts = parse_host_list(payload.get("host"))
    target = hosts[0]
    ssh_user = str(payload.get("ssh_user") or "admin").strip()
    if not USER_RE.match(ssh_user):
        raise ValueError("Invalid SSH username.")
    ssh_pass = str(payload.get("ssh_pass") or "")

    if not ssh_pass and not DC_SSH_KEY.is_file():
        return {
            "ok": False,
            "error": f"No DC SSH key is configured and no SSH password was provided for '{ssh_user}@{target}'. Enter the local admin SSH username & ephemeral password, or generate/install the DC SSH key first.",
        }

    ssh_base = [
        "ssh",
        "-T",
        "-o", "ConnectTimeout=6",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "NumberOfPasswordPrompts=1",
        "-o", "PreferredAuthentications=publickey,password,keyboard-interactive",
    ]
    if DC_SSH_KEY.is_file():
        ssh_base += ["-i", str(DC_SSH_KEY)]
    if not ssh_pass:
        ssh_base += ["-o", "BatchMode=yes"]

    # When probing passwordless with the DC SSH key, try the dedicated key-only service account first.
    cand_users = [ssh_user]
    if not ssh_pass and DC_SSH_KEY.is_file() and ssh_user != DEPLOY_SVC_USER:
        cand_users = [DEPLOY_SVC_USER, ssh_user]

    env = dict(os.environ)
    if ssh_pass:
        if not shutil.which("sshpass"):
            return {"ok": False, "error": "sshpass is not installed on the DC. Install sshpass or use DC SSH key authentication."}
        env["SSHPASS"] = ssh_pass

    res = None
    for cand_u in cand_users:
        ssh_cmd = [*ssh_base, f"{cand_u}@{target}", "python3 -"]
        run_cmd = ["sshpass", "-e", *ssh_cmd] if ssh_pass else ssh_cmd
        try:
            res = subprocess.run(
                run_cmd,
                input=PROBE_REMOTE_PY,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"SSH probe timed out connecting to '{target}'."}
        if res.returncode == 0:
            break

    assert res is not None
    if res.returncode != 0:
        err = (res.stderr or res.stdout or f"SSH failed (exit {res.returncode})").strip()
        if "permission denied" in err.lower():
            err = f"{err} — Check local SSH username ('{ssh_user}') and ephemeral password, or install the DC SSH key on {target} first."
        resp: dict[str, Any] = {"ok": False, "error": err[:380]}
        if is_host_key_mismatch(err):
            resp["host_key_mismatch"] = True
            resp["host"] = target
        return resp

    try:
        info = json.loads(res.stdout.strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "error": f"Unexpected probe output: {res.stdout.strip()[:200]}"}

    latest = read_latest_agent_version()
    latest_sha = read_latest_agent_sha256()
    info["target"] = target
    info["latest_version"] = latest
    info["latest_sha256"] = latest_sha
    info["status"] = classify_agent_status(info.get("agent_version"), latest, info.get("agent_sha256"), latest_sha)
    return {"ok": True, "probe": info}


def run_deploy_stream(payload: dict[str, Any]) -> int:
    """Invoke client/deploy.sh and/or registered Contract v1 extension deployers with ephemeral env secrets."""
    cdir = locate_client_dir()
    hosts = parse_host_list(payload.get("hosts"))
    ext_req_raw = payload.get("ext_deploy")
    ext_req = [str(x).strip().lower() for x in ext_req_raw] if isinstance(ext_req_raw, list) else []
    ext_map = {e["id"]: e for e in discover_extension_deployers()}
    ext_selected = [ext_map[eid] for eid in dict.fromkeys(ext_req) if eid in ext_map]

    tasks = parse_tasks(payload.get("tasks"), allow_empty=bool(ext_selected))
    if tasks and not cdir:
        sys.stdout.write("ERROR: /opt/linux-ad-gpo/client/deploy.sh not found on server.\n")
        return 1

    ssh_user = str(payload.get("ssh_user") or "admin").strip()
    if not USER_RE.match(ssh_user):
        raise ValueError("Invalid SSH username.")
    ad_user = str(payload.get("ad_user") or "Administrator").strip()
    if not USER_RE.match(ad_user):
        raise ValueError("Invalid AD username.")
    ad_ou = str(payload.get("ad_ou") or "").strip()
    if ad_ou and not OU_RE.match(ad_ou):
        raise ValueError("Invalid AD OU.")

    ssh_pass = str(payload.get("ssh_pass") or "")
    ad_pass = str(payload.get("ad_pass") or "")
    if ssh_pass and not shutil.which("sshpass"):
        sys.stdout.write("ERROR: sshpass is not installed on this DC. Install 'sshpass' or use DC SSH key authentication.\n")
        return 1

    env = dict(os.environ)
    env["GPO_NON_INTERACTIVE"] = "1"
    env["SSH_KEY_FILE"] = str(DC_SSH_KEY)
    env["SUDO_PASS"] = ssh_pass
    env["AD_JOIN_PASS"] = ad_pass

    def _stream_cmd(cmd: list[str]) -> int:
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
        return proc.wait()

    rc = 0
    do_reboot = "reboot" in tasks
    core_tasks = [t for t in tasks if t != "reboot"]

    if core_tasks:
        assert cdir is not None
        cmd = [
            "bash",
            str(cdir / "deploy.sh"),
            "--host", ",".join(hosts),
            "--tasks", ",".join(core_tasks),
            "--ssh-user", ssh_user,
            "--ad-user", ad_user,
        ]
        if ad_ou:
            cmd += ["--ad-ou", ad_ou]
        rc = _stream_cmd(cmd)

    if rc == 0 and ext_selected:
        for ext in ext_selected:
            sys.stdout.write(f"\n══ Extension Deploy: {ext['name']} ({ext['id']}) ══\n")
            sys.stdout.flush()
            ext_rc = _stream_cmd([
                "bash",
                ext["script"],
                "--host", ",".join(hosts),
                "--ssh-user", ssh_user,
            ])
            if ext_rc != 0:
                rc = ext_rc
                break

    if rc == 0 and do_reboot:
        assert cdir is not None
        sys.stdout.write("\n══ Rebooting Target Workstation(s) ══\n")
        sys.stdout.flush()
        rc = _stream_cmd([
            "bash",
            str(cdir / "deploy.sh"),
            "--host", ",".join(hosts),
            "--tasks", "reboot",
            "--ssh-user", ssh_user,
        ])

    CORE.audit_record(
        "client_deploy",
        ",".join(hosts),
        rc == 0,
        {"tasks": tasks, "extensions": [e["id"] for e in ext_selected], "ssh_user": ssh_user, "exit_code": rc},
    )
    return rc


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    try:
        if cmd == "state":
            print(json.dumps(build_state(), ensure_ascii=False))
        elif cmd == "init_key":
            print(json.dumps(init_dc_ssh_key(), ensure_ascii=False))
        elif cmd == "discover":
            print(json.dumps(discover_lan_hosts(), ensure_ascii=False))
        elif cmd == "check_online":
            payload = json.loads(sys.stdin.read() or "{}")
            print(json.dumps(check_online_hosts(payload), ensure_ascii=False))
        elif cmd == "probe":
            payload = json.loads(sys.stdin.read() or "{}")
            print(json.dumps(probe_host(payload), ensure_ascii=False))
        elif cmd == "forget_host_key":
            payload = json.loads(sys.stdin.read() or "{}")
            print(json.dumps(forget_known_host(payload), ensure_ascii=False))
        elif cmd == "deploy":
            payload = json.loads(sys.stdin.read() or "{}")
            raise SystemExit(run_deploy_stream(payload))
        else:
            print(json.dumps({"ok": False, "error": f"Unknown command: {cmd}"}))
    except ValueError as exc:
        if cmd == "deploy":
            sys.stdout.write(f"ERROR: {exc}\n")
            raise SystemExit(2)
        print(json.dumps({"ok": False, "error": str(exc)}))
