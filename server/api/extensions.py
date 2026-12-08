# SPDX-License-Identifier: GPL-3.0-or-later
"""Extension manifest registry reader (Contract v1 extensions.d/)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

EXT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class ExtensionRegistry:
    """Reads registered extension manifests from /etc/linux-ad-gpo/extensions.d/*.json."""

    def __init__(self, extensions_dir: str | Path) -> None:
        self.extensions_dir = Path(extensions_dir)

    def list_extensions(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.extensions_dir.is_dir():
            return items
        for path in sorted(self.extensions_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                ext_id = str(data.get("id") or path.stem).strip().lower()
                name = str(data.get("name") or "").strip()
                version = str(data.get("version") or "").strip()
                contract_ver = str(data.get("contract_version") or "").strip()
                if not EXT_ID_RE.match(ext_id) or not name or not version or not contract_ver:
                    continue
                items.append({
                    "id": ext_id,
                    "name": name,
                    "version": version,
                    "contract_version": contract_ver,
                    "description": str(data.get("description") or ""),
                    "ui_url": str(data.get("ui_url") or ""),
                    "health_url": str(data.get("health_url") or ""),
                })
            except Exception:
                continue
        items.sort(key=lambda x: x["id"])
        return items
