# SPDX-License-Identifier: GPL-3.0-or-later
"""Atomic file I/O and network/host sanitization utilities."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
HOST_CLEAN_RE = re.compile(r"[^A-Za-z0-9._-]")


def sanitize_host(raw_host: str | None) -> str:
    """Return a clean uppercase short hostname (max 64 chars) or 'UNKNOWN'."""
    text = str(raw_host or "").strip()
    short = text.split(".", 1)[0]
    cleaned = HOST_CLEAN_RE.sub("", short).lstrip(".")
    return cleaned.upper()[:64] or "UNKNOWN"


def normalize_mac(raw_mac: str | None) -> str:
    """Normalize a MAC address to AA:BB:CC:DD:EE:FF, or return '' if invalid."""
    val = str(raw_mac or "").strip().replace("-", ":").upper()
    if MAC_RE.match(val) and val != "00:00:00:00:00:00":
        return val
    return ""


def arp_mac_for_ip(ip_addr: str | None, arp_path: str = "/proc/net/arp") -> str:
    """Resolve MAC address for a LAN peer from the kernel ARP table."""
    ip_clean = str(ip_addr or "").replace("::ffff:", "").strip()
    if not ip_clean or ip_clean in ("127.0.0.1", "::1"):
        return ""
    try:
        with open(arp_path, "r", encoding="utf-8") as fh:
            next(fh, None)
            for line in fh:
                parts = line.split()
                if len(parts) >= 4 and parts[0] == ip_clean:
                    mac = normalize_mac(parts[3])
                    if mac:
                        return mac
    except OSError:
        pass
    return ""


def write_json_atomic(path: str | Path, data: Any, mode: int = 0o644) -> None:
    """Write JSON atomically using a temporary file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_bytes_atomic(path: str | Path, raw: bytes, mode: int = 0o644) -> None:
    """Write raw bytes atomically using a temporary file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(raw)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
