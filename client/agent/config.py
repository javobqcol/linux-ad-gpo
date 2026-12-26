# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration loader for linux-ad-gpo workstation agent."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_AGENT_CONF = "/etc/linux-ad-gpo/agent.conf"


def parse_kv_file(path: str | Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return cfg
    for raw_line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


@dataclass
class AgentConfig:
    """Typed configuration for linux-ad-gpo-agent."""

    api_urls: list[str] = field(default_factory=lambda: ["https://127.0.0.1:8760"])
    domain: str = "ad.example.internal"
    realm: str = "AD.EXAMPLE.INTERNAL"
    ca_cert: str = "/etc/linux-ad-gpo/ca.pem"
    token_file: str = "/etc/linux-ad-gpo/agent.token"
    run_dir: str = "/run/linux-ad-gpo"
    cache_dir: str = "/var/cache/linux-ad-gpo"
    backgrounds_dir: str = "/usr/local/share/backgrounds"
    sddm_theme_dir: str = "/usr/share/sddm/themes/linux-ad-gpo"
    chrome_policy_dirs: list[str] = field(
        default_factory=lambda: [
            "/etc/opt/chrome/policies/managed",
            "/etc/chromium/policies/managed",
            "/var/snap/chromium/current/policies/managed",
            "/etc/brave/policies/managed",
            "/etc/opt/edge/policies/managed",
        ]
    )
    firefox_policy_dirs: list[str] = field(
        default_factory=lambda: [
            "/etc/firefox/policies",
            "/etc/firefox-esr/policies",
            "/etc/librewolf/policies",
        ]
    )

    @property
    def hostname_short(self) -> str:
        try:
            raw = Path("/etc/hostname").read_text(encoding="utf-8").strip()
        except OSError:
            raw = socket.gethostname()
        return (raw.split(".", 1)[0] or "UNKNOWN").upper()

    @property
    def xdg_base(self) -> Path:
        return Path(self.run_dir) / "xdg"

    @property
    def guards_base(self) -> Path:
        return Path(self.run_dir) / "guards"

    @property
    def state_dir(self) -> Path:
        return Path(self.run_dir) / "state"

    @property
    def firefox_dropin_dir(self) -> Path:
        return Path(self.run_dir) / "firefox-policies.d"

    @property
    def inventory_dropin_dir(self) -> Path:
        return Path(self.run_dir) / "inventory.d"

    @property
    def shares_base(self) -> Path:
        return Path(self.run_dir) / "shares"

    @classmethod
    def from_file(cls, conf_path: str | Path | None = None) -> "AgentConfig":
        path = Path(conf_path or os.environ.get("LINUX_AD_GPO_AGENT_CONF", DEFAULT_AGENT_CONF))
        raw = parse_kv_file(path)

        urls_raw = raw.get("API_URLS") or raw.get("SERVER_URL") or "https://127.0.0.1:8760"
        api_urls = [u.strip().rstrip("/") for u in urls_raw.split(",") if u.strip()]
        domain = (raw.get("DOMAIN") or "ad.example.internal").strip().lower()
        realm = (raw.get("REALM") or domain.upper()).strip().upper()

        return cls(
            api_urls=api_urls or ["https://127.0.0.1:8760"],
            domain=domain,
            realm=realm,
            ca_cert=raw.get("CA_CERT", "/etc/linux-ad-gpo/ca.pem"),
            token_file=raw.get("TOKEN_FILE", "/etc/linux-ad-gpo/agent.token"),
            run_dir=raw.get("RUN_DIR", "/run/linux-ad-gpo"),
            cache_dir=raw.get("CACHE_DIR", "/var/cache/linux-ad-gpo"),
            backgrounds_dir=raw.get("BACKGROUNDS_DIR", "/usr/local/share/backgrounds"),
            sddm_theme_dir=raw.get("SDDM_THEME_DIR", "/usr/share/sddm/themes/linux-ad-gpo"),
        )
