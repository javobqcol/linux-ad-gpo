# SPDX-License-Identifier: GPL-3.0-or-later
"""Structured JSONL audit logger for linux-ad-gpo."""

from __future__ import annotations

import datetime
import json
import os
import threading
from pathlib import Path
from typing import Any


class AuditLogger:
    """Thread-safe structured JSONL audit log writer."""

    def __init__(self, log_path: str | Path) -> None:
        self.log_path = Path(log_path)
        self._lock = threading.RLock()

    def record(
        self,
        *,
        action: str,
        actor: str,
        role: str,
        target: str = "",
        ok: bool = True,
        source_ip: str = "",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "action": action,
            "actor": actor,
            "role": role,
            "target": target,
            "ok": bool(ok),
            "source_ip": source_ip,
        }
        if details:
            entry["details"] = details

        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                existed = self.log_path.exists()
                with open(self.log_path, "a", encoding="utf-8") as fh:
                    fh.write(line)
                if not existed:
                    try:
                        os.chmod(self.log_path, 0o640)
                    except OSError:
                        pass
            except OSError:
                # Audit failures must never crash an API request, though caller gets the entry.
                pass
        return entry
