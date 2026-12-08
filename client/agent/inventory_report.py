# SPDX-License-Identifier: GPL-3.0-or-later
"""Workstation inventory collector (including Contract v1 inventory.d/*.json snippets)."""

from __future__ import annotations

import datetime
import json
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
