# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTPS/HTTP Core API client with multi-DC failover and local offline GPO cache."""

from __future__ import annotations

import json
import os
import re
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .config import AgentConfig


class CoreApiClient:
    """Talks to linux-ad-gpo-api (/api/v1/*) with CA verification, token auth, and failover."""

    def __init__(self, config: AgentConfig) -> None:
        self.config = config

    def _read_token(self) -> str:
        p = Path(self.config.token_file)
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8").strip()
            except OSError:
                return ""
        return ""

    def _ssl_context(self, url: str) -> ssl.SSLContext | None:
        if not url.startswith("https://"):
            return None
        ca = Path(self.config.ca_cert)
        if ca.is_file():
            return ssl.create_default_context(cafile=str(ca))
        return ssl.create_default_context()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = dict(extra or {})
        tok = self._read_token()
        if tok:
            hdrs["X-API-Token"] = tok
        return hdrs

    def _cache_path(self, user: str) -> Path:
        safe_u = re.sub(r"[^A-Za-z0-9._-]", "_", (user or "machine").lower())[:64]
        return Path(self.config.cache_dir) / f"gpo-{safe_u}.json"

    def save_offline_cache(self, user: str, payload: dict[str, Any]) -> None:
        try:
            target = self._cache_path(user)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        except OSError:
            pass

    def load_offline_cache(self, user: str) -> dict[str, Any] | None:
        p = self._cache_path(user)
        if not p.is_file():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["from_cache"] = True
                return data
        except Exception:
            return None
        return None

    def fetch_gpo(self, host: str, user: str, *, timeout: float = 4.0) -> tuple[dict[str, Any] | None, str]:
        """Fetch evaluated GPO with multi-DC failover and offline cache fallback."""
        qs = urlencode({"host": host, "user": user})
        last_err = ""
        for base in self.config.api_urls:
            url = f"{base}/api/v1/gpo?{qs}"
            try:
                req = Request(url, headers=self._headers(), method="GET")
                with urlopen(req, timeout=timeout, context=self._ssl_context(url)) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("ok"):
                    self.save_offline_cache(user, data)
                    return data, ""
            except Exception as exc:
                last_err = str(exc)
                continue

        cached = self.load_offline_cache(user)
        if cached is not None:
            return cached, f"offline_cache ({last_err})"
        return None, last_err or "unreachable"

    def download_wallpaper(self, filename: str, *, timeout: float = 6.0) -> bytes | None:
        safe = os.path.basename(str(filename or "").strip())
        if not safe:
            return None
        for base in self.config.api_urls:
            url = f"{base}/api/v1/wallpapers/{quote(safe)}"
            try:
                req = Request(url, headers=self._headers(), method="GET")
                with urlopen(req, timeout=timeout, context=self._ssl_context(url)) as resp:
                    blob = resp.read()
                if blob:
                    return blob
            except Exception:
                continue
        return None

    def download_user_photo(self, username: str, *, timeout: float = 5.0) -> bytes | None:
        clean = str(username or "").split("\\")[-1].split("@")[0].strip()
        if not clean or "/" in clean:
            return None
        for base in self.config.api_urls:
            url = f"{base}/api/v1/users/{quote(clean, safe='')}/photo"
            try:
                req = Request(url, headers=self._headers(), method="GET")
                with urlopen(req, timeout=timeout, context=self._ssl_context(url)) as resp:
                    blob = resp.read()
                if blob:
                    return blob
            except Exception:
                continue
        return None

    def post_inventory(self, payload: dict[str, Any], *, timeout: float = 4.0) -> bool:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for base in self.config.api_urls:
            url = f"{base}/api/v1/inventory"
            try:
                req = Request(
                    url,
                    data=body,
                    headers=self._headers({"Content-Type": "application/json"}),
                    method="POST",
                )
                with urlopen(req, timeout=timeout, context=self._ssl_context(url)) as resp:
                    if 200 <= resp.status < 300:
                        return True
            except Exception:
                continue
        return False
