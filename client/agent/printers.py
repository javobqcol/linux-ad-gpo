# SPDX-License-Identifier: GPL-3.0-or-later
"""Declarative CUPS network printer GPO sync (IPP Everywhere via lpadmin, zero-tattooing revert).

Manages only queues explicitly tracked in /var/cache/linux-ad-gpo/managed-printers.json
so locally configured or USB printers are never disturbed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import AgentConfig

PRINTER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
PRINTER_URI_RE = re.compile(r"^(ipps?|socket|lpd)://[A-Za-z0-9._:@%/-]{3,240}$")
MANAGED_STATE_FILE = "managed-printers.json"


def _printer_fingerprint(spec: dict[str, Any]) -> str:
    canonical = json.dumps(
        {
            "uri": spec.get("uri", ""),
            "location": spec.get("location", ""),
            "description": spec.get("description", ""),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _load_managed_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {"queues": {}, "default": ""}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                "queues": raw.get("queues") if isinstance(raw.get("queues"), dict) else {},
                "default": str(raw.get("default") or ""),
            }
    except Exception:
        pass
    return {"queues": {}, "default": ""}


def _save_managed_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if not state.get("queues") and not state.get("default"):
        state_path.unlink(missing_ok=True)
        return
    tmp = state_path.with_name(f".{state_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, state_path)


def _list_existing_cups_queues(lpstat_bin: str) -> set[str]:
    if not lpstat_bin:
        return set()
    try:
        res = subprocess.run([lpstat_bin, "-p"], capture_output=True, text=True, timeout=5, check=False)
        if res.returncode != 0:
            return set()
        queues: set[str] = set()
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].lower() in ("printer", "impresora"):
                queues.add(parts[1].strip())
        return queues
    except Exception:
        return set()


def sync_printers(
    config: AgentConfig,
    rules: dict[str, Any],
    *,
    lpadmin_bin: str | None = None,
    lpstat_bin: str | None = None,
) -> dict[str, Any]:
    """Apply or cleanly revert GPO-managed CUPS queues using driverless IPP Everywhere."""
    lpadmin = lpadmin_bin or shutil.which("lpadmin") or ("/usr/sbin/lpadmin" if os.path.isfile("/usr/sbin/lpadmin") else "")
    if not lpadmin:
        return {"available": False, "added": [], "removed": [], "default": ""}
    lpstat = lpstat_bin or shutil.which("lpstat") or ("/usr/bin/lpstat" if os.path.isfile("/usr/bin/lpstat") else "")

    state_path = Path(config.cache_dir) / MANAGED_STATE_FILE
    prev_state = _load_managed_state(state_path)
    prev_queues: dict[str, str] = dict(prev_state["queues"])
    prev_default: str = str(prev_state.get("default") or "")

    enabled = rules.get("printers_enabled") is True and isinstance(rules.get("printers"), list)
    desired: dict[str, dict[str, Any]] = {}
    desired_default = ""
    if enabled:
        for item in rules.get("printers") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            uri = str(item.get("uri") or "").strip()
            if not name or not PRINTER_NAME_RE.match(name):
                continue
            if not uri or not PRINTER_URI_RE.match(uri):
                continue
            if str(item.get("state") or "present").strip().lower() != "present":
                continue
            desired[name] = {
                "name": name,
                "uri": uri,
                "location": str(item.get("location") or "").strip()[:80],
                "description": str(item.get("description") or "").strip()[:120],
                "default": bool(item.get("default", False)),
            }
            if desired[name]["default"]:
                desired_default = name

    existing_cups = _list_existing_cups_queues(lpstat)
    added: list[str] = []
    removed: list[str] = []
    new_queues: dict[str, str] = {}

    # 1. Remove previously GPO-managed queues that are no longer desired (never touch local unmanaged printers)
    for old_name in list(prev_queues.keys()):
        if old_name not in desired:
            subprocess.run([lpadmin, "-x", old_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False)
            removed.append(old_name)

    # 2. Ensure desired queues exist and match fingerprint
    for name, spec in desired.items():
        fp = _printer_fingerprint(spec)
        if prev_queues.get(name) == fp and (not existing_cups or name in existing_cups):
            new_queues[name] = fp
            continue

        base_cmd = [lpadmin, "-p", name, "-E", "-v", spec["uri"]]
        if spec["location"]:
            base_cmd += ["-L", spec["location"]]
        if spec["description"]:
            base_cmd += ["-D", spec["description"]]

        # Prefer official driverless IPP Everywhere; fall back to raw for legacy socket:// / lpd:// printers
        model = "everywhere" if spec["uri"].lower().startswith(("ipp://", "ipps://")) else "raw"
        res = subprocess.run([*base_cmd, "-m", model], capture_output=True, text=True, timeout=15, check=False)
        if res.returncode != 0 and model == "everywhere":
            res = subprocess.run([*base_cmd, "-m", "raw"], capture_output=True, text=True, timeout=15, check=False)
        if res.returncode == 0:
            new_queues[name] = fp
            added.append(name)

    # 3. Default printer
    active_default = ""
    if desired_default and desired_default in new_queues:
        if prev_default != desired_default or desired_default in added:
            subprocess.run([lpadmin, "-d", desired_default], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=False)
        active_default = desired_default

    _save_managed_state(state_path, {"queues": new_queues, "default": active_default})
    return {"available": True, "added": added, "removed": removed, "default": active_default}
