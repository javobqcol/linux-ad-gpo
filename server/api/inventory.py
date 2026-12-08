# SPDX-License-Identifier: GPL-3.0-or-later
"""Atomic host inventory store (including MACs and client extension snippets)."""

from __future__ import annotations

import datetime
import json
import threading
from pathlib import Path
from typing import Any

from .atomic import arp_mac_for_ip, normalize_mac, sanitize_host, write_json_atomic

MAX_EXTENSIONS = 32


class InventoryStore:
    """Stores per-host JSON inventory records under inventory_dir/<HOST>.json."""

    def __init__(self, inventory_dir: str | Path) -> None:
        self.inventory_dir = Path(inventory_dir)
        self._lock = threading.RLock()

    def _sanitize_extensions(self, raw_ext: Any) -> dict[str, Any]:
        if not isinstance(raw_ext, dict):
            return {}
        clean: dict[str, Any] = {}
        for idx, (k, v) in enumerate(raw_ext.items()):
            if idx >= MAX_EXTENSIONS:
                break
            key = str(k or "").strip()[:48]
            if not key or not isinstance(v, dict):
                continue
            clean[key] = v
        return clean

    def upsert(self, payload: dict[str, Any], peer_ip: str = "") -> dict[str, Any]:
        """Validate, enrich (MAC/timestamp), and atomically persist a host record."""
        host = sanitize_host(payload.get("host"))
        if host == "UNKNOWN":
            raise ValueError("invalid_host")

        mac = normalize_mac(payload.get("mac")) or arp_mac_for_ip(peer_ip)
        now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        with self._lock:
            self.inventory_dir.mkdir(parents=True, exist_ok=True)
            path = self.inventory_dir / f"{host}.json"
            existing: dict[str, Any] = {}
            if path.is_file():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    existing = {}

            # Preserve previously learned MAC if this report didn't include one
            if not mac:
                mac = normalize_mac(existing.get("mac"))

            record: dict[str, Any] = {
                "host": host,
                "ip": str(payload.get("ip") or peer_ip or existing.get("ip") or "").replace("::ffff:", ""),
                "mac": mac,
                "distro": str(payload.get("distro") or existing.get("distro") or ""),
                "agent_version": str(payload.get("agent_version") or payload.get("version") or ""),
                "active_user": str(payload.get("active_user") or payload.get("user") or ""),
                "policies": payload.get("policies") if isinstance(payload.get("policies"), list) else [],
                "policy": str(payload.get("policy") or ""),
                "rules_hash": str(payload.get("rules_hash") or ""),
                "flatpak_status": payload.get("flatpak_status") if isinstance(payload.get("flatpak_status"), dict) else {},
                "extensions": self._sanitize_extensions(payload.get("extensions")),
                "ok": bool(payload.get("ok", True)),
                "error": str(payload.get("error") or ""),
                "timestamp": str(payload.get("timestamp") or now_iso),
                "updated_at": now_iso,
            }
            write_json_atomic(path, record, mode=0o644)
            return record

    def list_hosts(self) -> list[dict[str, Any]]:
        """Return all host inventory records sorted by hostname."""
        hosts: list[dict[str, Any]] = []
        with self._lock:
            if not self.inventory_dir.is_dir():
                return hosts
            for entry in sorted(self.inventory_dir.glob("*.json")):
                try:
                    data = json.loads(entry.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data.setdefault("host", entry.stem)
                        hosts.append(data)
                except Exception:
                    hosts.append({"host": entry.stem, "ok": False, "error": "invalid_json"})
        return hosts
