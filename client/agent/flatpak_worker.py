# SPDX-License-Identifier: GPL-3.0-or-later
"""Declarative Flatpak software deployment worker (Machine-scope GPO)."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import AgentConfig

FLATPAK_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$")
DEFAULT_FLATHUB_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"


def compute_flatpak_plan(desired_apps: list[Any], installed_ids: set[str]) -> dict[str, list[str]]:
    """Compute pure install/remove lists from desired GPO entries and installed app IDs."""
    installed_low = {i.lower(): i for i in installed_ids}
    to_install: list[str] = []
    to_remove: list[str] = []
    seen: set[str] = set()

    for item in desired_apps or []:
        if isinstance(item, str):
            app_id, state = item.strip(), "install"
        elif isinstance(item, dict):
            app_id = str(item.get("id") or "").strip()
            state = str(item.get("state") or "install").strip().lower()
        else:
            continue
        if not app_id or not FLATPAK_ID_RE.match(app_id):
            continue
        key = app_id.lower()
        if key in seen or state == "unset":
            continue
        seen.add(key)

        if state == "install" and key not in installed_low:
            to_install.append(app_id)
        elif state == "absent" and key in installed_low:
            to_remove.append(installed_low[key])

    return {"install": to_install, "remove": to_remove}


def flatpak_spec_hash(rules: dict[str, Any]) -> str:
    spec = {
        "enabled": bool(rules.get("flatpak_enabled")),
        "remote_name": str(rules.get("flatpak_remote_name") or "flathub").strip(),
        "remote_url": str(rules.get("flatpak_remote_url") or DEFAULT_FLATHUB_URL).strip(),
        "apps": rules.get("flatpak_apps") if isinstance(rules.get("flatpak_apps"), list) else [],
    }
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode("utf-8")).hexdigest()


def write_flatpak_desired_if_changed(config: AgentConfig, rules: dict[str, Any]) -> bool:
    """Write desired Flatpak spec if hash changed; returns True when worker should run."""
    if rules.get("flatpak_enabled") is not True:
        return False
    desired_path = Path(config.run_dir) / "flatpak-desired.json"
    sig_path = Path(config.run_dir) / "flatpak-desired.sha256"
    new_hash = flatpak_spec_hash(rules)
    old_hash = sig_path.read_text(encoding="utf-8").strip() if sig_path.is_file() else ""
    if new_hash == old_hash and desired_path.is_file():
        return False

    payload = {
        "remote_name": str(rules.get("flatpak_remote_name") or "flathub").strip(),
        "remote_url": str(rules.get("flatpak_remote_url") or DEFAULT_FLATHUB_URL).strip(),
        "apps": rules.get("flatpak_apps") if isinstance(rules.get("flatpak_apps"), list) else [],
        "hash": new_hash,
    }
    desired_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = desired_path.with_name(f".{desired_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, desired_path)
    sig_path.write_text(new_hash + "\n", encoding="utf-8")
    return True


def _list_installed_system_flatpaks() -> set[str]:
    proc = subprocess.run(
        ["flatpak", "list", "--system", "--app", "--columns=application"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if proc.returncode != 0:
        return set()
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def run_flatpak_worker(config: AgentConfig) -> dict[str, Any]:
    """Execute pending Flatpak installs/removals and persist flatpak-status.json."""
    desired_path = Path(config.run_dir) / "flatpak-desired.json"
    status_path = Path(config.run_dir) / "flatpak-status.json"
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if not desired_path.is_file():
        return {"ok": True, "skipped": "no_desired_spec"}
    if not shutil.which("flatpak"):
        status = {"ok": False, "error": "flatpak_not_installed", "updated_at": now_iso}
        status_path.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
        return status

    spec = json.loads(desired_path.read_text(encoding="utf-8"))
    remote_name = re.sub(r"[^A-Za-z0-9._-]", "", str(spec.get("remote_name") or "flathub")) or "flathub"
    remote_url = str(spec.get("remote_url") or DEFAULT_FLATHUB_URL).strip()
    if remote_url.startswith(("http://", "https://")):
        subprocess.run(
            ["flatpak", "remote-add", "--if-not-exists", "--system", remote_name, remote_url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False,
        )

    installed = _list_installed_system_flatpaks()
    plan = compute_flatpak_plan(spec.get("apps") or [], installed)
    done_install, done_remove, failed = [], [], []

    for app_id in plan["install"]:
        res = subprocess.run(
            ["flatpak", "install", "-y", "--noninteractive", "--system", remote_name, app_id],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=600, check=False,
        )
        if res.returncode == 0:
            done_install.append(app_id)
        else:
            failed.append({"id": app_id, "op": "install", "error": (res.stderr or "").strip()[:200]})

    for app_id in plan["remove"]:
        res = subprocess.run(
            ["flatpak", "uninstall", "-y", "--noninteractive", "--system", app_id],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=300, check=False,
        )
        if res.returncode == 0:
            done_remove.append(app_id)
        else:
            failed.append({"id": app_id, "op": "remove", "error": (res.stderr or "").strip()[:200]})

    status = {
        "ok": len(failed) == 0,
        "installed": done_install,
        "removed": done_remove,
        "failed": failed,
        "updated_at": now_iso,
    }
    tmp = status_path.with_name(f".{status_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, status_path)
    return status
