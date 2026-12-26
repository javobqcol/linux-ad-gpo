# SPDX-License-Identifier: GPL-3.0-or-later
"""Workstation inventory collector (including Contract v1 inventory.d/*.json snippets)."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from . import AGENT_VERSION
from .config import AgentConfig

MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")
MAX_SNIPPET_BYTES = 16 * 1024


def detect_primary_mac(sys_net_dir: str | Path = "/sys/class/net") -> str:
    base = Path(sys_net_dir)
    if not base.is_dir():
        return ""
    for dev in sorted(base.iterdir()):
        if dev.name == "lo" or (dev / "wireless").exists() or not (dev / "device").exists():
            continue
        addr_file = dev / "address"
        if addr_file.is_file():
            try:
                mac = addr_file.read_text(encoding="utf-8").strip().upper()
                if MAC_RE.match(mac) and mac != "00:00:00:00:00:00":
                    return mac
            except OSError:
                continue
    return ""


def detect_sddm_hw_state(
    sys_net_dir: str | Path = "/sys/class/net",
    sys_power_dir: str | Path = "/sys/class/power_supply",
) -> dict[str, Any]:
    """Detect network type (ethernet/wifi/offline) and laptop battery status for SDDM greeter."""
    has_eth = False
    has_wifi = False
    net_base = Path(sys_net_dir)
    if net_base.is_dir():
        for dev in sorted(net_base.iterdir()):
            if dev.name == "lo" or not (dev / "device").exists():
                continue
            state_f = dev / "operstate"
            try:
                state = state_f.read_text(encoding="utf-8").strip().lower() if state_f.is_file() else ""
            except OSError:
                state = ""
            if state != "up":
                continue
            if (dev / "wireless").exists():
                has_wifi = True
            else:
                has_eth = True

    if has_eth:
        net_type = "ethernet"
    elif has_wifi:
        net_type = "wifi"
    else:
        net_type = "offline"

    has_battery = False
    battery_pct = 0
    battery_charging = False
    pwr_base = Path(sys_power_dir)
    if pwr_base.is_dir():
        for ps in sorted(pwr_base.iterdir()):
            if not ps.name.upper().startswith("BAT"):
                continue
            cap_f = ps / "capacity"
            st_f = ps / "status"
            if cap_f.is_file():
                try:
                    battery_pct = max(0, min(100, int(cap_f.read_text(encoding="utf-8").strip())))
                    has_battery = True
                except (OSError, ValueError):
                    pass
                try:
                    st_val = st_f.read_text(encoding="utf-8").strip().lower() if st_f.is_file() else ""
                    battery_charging = st_val in ("charging", "full")
                except OSError:
                    pass
                break

    return {
        "net_type": net_type,
        "has_battery": has_battery,
        "battery_pct": battery_pct,
        "battery_charging": battery_charging,
    }


def write_sddm_hw_state(config: AgentConfig) -> Path:
    """Persist world-readable /run/linux-ad-gpo/sddm-hw.json for the SDDM QML greeter."""
    state = detect_sddm_hw_state()
    target = Path(config.run_dir) / "sddm-hw.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".sddm-hw.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
    return target


def detect_distro(os_release_path: str | Path = "/etc/os-release") -> str:
    p = Path(os_release_path)
    if not p.is_file():
        return "linux"
    data: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data.get("PRETTY_NAME") or data.get("ID") or "linux"


def collect_extension_snippets(inventory_dropin_dir: str | Path) -> dict[str, Any]:
    """Read valid JSON snippets (<= 16 KiB) from /run/linux-ad-gpo/inventory.d/*.json."""
    out: dict[str, Any] = {}
    dpath = Path(inventory_dropin_dir)
    if not dpath.is_dir():
        return out
    for entry in sorted(dpath.glob("*.json")):
        try:
            if entry.is_symlink() or entry.stat().st_size > MAX_SNIPPET_BYTES:
                continue
            parsed = json.loads(entry.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                ext_id = re.sub(r"[^a-z0-9._-]", "", entry.stem.lower())[:48]
                if ext_id:
                    out[ext_id] = parsed
        except Exception:
            continue
    return out


def compute_agent_sha256(agent_dir: Path | None = None) -> str:
    """Return a short deterministic SHA-256 digest of all agent/*.py files."""
    adir = agent_dir or Path(__file__).resolve().parent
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


def detect_reboot_required() -> bool:
    """Detect pending kernel/OS reboot across Debian, Arch, Fedora, and openSUSE."""
    if Path("/var/run/reboot-required").is_file() or Path("/run/reboot-required").is_file():
        return True
    try:
        running = os.uname().release
        if running and Path("/lib/modules").is_dir() and not (Path("/lib/modules") / running).is_dir():
            return True
    except OSError:
        pass
    return False


def build_inventory_payload(
    config: AgentConfig,
    *,
    active_user: str,
    policies: list[str],
    rules_hash: str,
    ok: bool,
    error: str = "",
) -> dict[str, Any]:
    fp_status: dict[str, Any] = {}
    fp_path = Path(config.run_dir) / "flatpak-status.json"
    if fp_path.is_file():
        try:
            loaded = json.loads(fp_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                fp_status = loaded
        except Exception:
            pass

    return {
        "host": config.hostname_short,
        "mac": detect_primary_mac(),
        "distro": detect_distro(),
        "agent_version": AGENT_VERSION,
        "agent_sha256": compute_agent_sha256(),
        "reboot_required": detect_reboot_required(),
        "active_user": active_user,
        "policies": policies,
        "policy": ", ".join(policies) if policies else "None",
        "rules_hash": rules_hash,
        "flatpak_status": fp_status,
        "extensions": collect_extension_snippets(config.inventory_dropin_dir),
        "ok": bool(ok),
        "error": error,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
