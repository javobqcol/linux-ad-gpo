# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration loader for linux-ad-gpo server services."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_CONF_PATH = "/etc/linux-ad-gpo/server.conf"


def parse_kv_file(path: str | Path) -> dict[str, str]:
    """Parse a shell-safe KEY="VALUE" configuration file."""
    cfg: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return cfg
    for raw_line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cfg[key.strip()] = val.strip().strip('"').strip("'")
    return cfg


def _detect_default_domain() -> str:
    fqdn = socket.getfqdn()
    if "." in fqdn:
        return fqdn.split(".", 1)[1].lower()
    return "ad.example.internal"


@dataclass
class ServerConfig:
    """Typed runtime configuration for linux-ad-gpo-api."""

    org_name: str = "Linux AD GPO"
    domain: str = ""
    realm: str = ""
    workgroup: str = ""
    dc_hostname: str = ""
    dc_role: str = "primary"
    dc_servers: list[str] = field(default_factory=list)
    server_ip: str = "127.0.0.1"
    bind_host: str = "0.0.0.0"
    api_port: int = 8760
    tls_enabled: bool = True
    tls_cert: str = "/etc/linux-ad-gpo/pki/server.crt"
    tls_key: str = "/etc/linux-ad-gpo/pki/server.key"
    ca_cert: str = "/etc/linux-ad-gpo/pki/ca.pem"
    tokens_dir: str = "/etc/linux-ad-gpo/tokens.d"
    extensions_dir: str = "/etc/linux-ad-gpo/extensions.d"
    inventory_dir: str = "/var/lib/linux-ad-gpo/inventory"
    backup_dir: str = "/var/lib/linux-ad-gpo/backups"
    backup_max_mb: int = 100
    backup_max_user_mb: int = 200
    backup_min_free_mb: int = 2048
    wallpapers_dir: str = "/srv/samba/wallpapers"
    thumb_cache_dir: str = "/tmp/linux-ad-gpo-wp-thumbs"
    audit_log_path: str = "/var/log/linux-ad-gpo/audit.jsonl"
    sam_ldb_path: str = "/var/lib/samba/private/sam.ldb"
    sysvol_gpo_dir: str = ""
    locale: str = "en_US.UTF-8"
    timezone: str = "UTC"
    keymap_console: str = "us"
    keymap_x11: str = "us"
    require_token: bool = True

    def __post_init__(self) -> None:
        if not self.domain:
            self.domain = _detect_default_domain()
        self.domain = self.domain.strip().lower()
        if not self.realm:
            self.realm = self.domain.upper()
        if not self.workgroup:
            self.workgroup = self.domain.split(".", 1)[0].upper()[:15]
        if not self.dc_hostname:
            self.dc_hostname = socket.gethostname().split(".", 1)[0].lower()
        if not self.dc_servers:
            self.dc_servers = [f"{self.dc_hostname}.{self.domain}"]
        if not self.sysvol_gpo_dir:
            self.sysvol_gpo_dir = f"/var/lib/samba/sysvol/{self.domain}/linux-gpo"

    @classmethod
    def from_file(cls, conf_path: str | Path | None = None) -> "ServerConfig":
        path = Path(conf_path or os.environ.get("LINUX_AD_GPO_CONF", DEFAULT_CONF_PATH))
        raw = parse_kv_file(path)

        def _bool(key: str, default: bool) -> bool:
            if key not in raw:
                return default
            return raw[key].strip().lower() in ("1", "true", "yes", "on")

        def _int(key: str, default: int) -> int:
            try:
                return int(raw[key]) if key in raw else default
            except ValueError:
                return default

        def _clean_regional(val: str | None, default: str) -> str:
            cleaned = (val or "").strip()
            if not cleaned or cleaned.lower() in ("(unset)", "n/a", "none"):
                return default
            return cleaned

        dc_servers_raw = raw.get("DC_SERVERS", "")
        dc_servers = [s.strip() for s in dc_servers_raw.split(",") if s.strip()]

        return cls(
            org_name=raw.get("ORG_NAME", "Linux AD GPO"),
            domain=raw.get("DOMAIN", ""),
            realm=raw.get("REALM", ""),
            workgroup=raw.get("WORKGROUP", ""),
            dc_hostname=raw.get("DC_HOSTNAME", ""),
            dc_role=raw.get("DC_ROLE", "primary").strip().lower() or "primary",
            dc_servers=dc_servers,
            server_ip=raw.get("SERVER_IP", "127.0.0.1"),
            bind_host=raw.get("GPO_API_BIND", "0.0.0.0"),
            api_port=_int("GPO_API_PORT", 8760),
            tls_enabled=_bool("GPO_API_TLS", True),
            tls_cert=raw.get("GPO_API_CERT", "/etc/linux-ad-gpo/pki/server.crt"),
            tls_key=raw.get("GPO_API_KEY", "/etc/linux-ad-gpo/pki/server.key"),
            ca_cert=raw.get("GPO_CA_CERT", "/etc/linux-ad-gpo/pki/ca.pem"),
            tokens_dir=raw.get("TOKENS_DIR", "/etc/linux-ad-gpo/tokens.d"),
            extensions_dir=raw.get("EXTENSIONS_DIR", "/etc/linux-ad-gpo/extensions.d"),
            inventory_dir=raw.get("INVENTORY_DIR", "/var/lib/linux-ad-gpo/inventory"),
            backup_dir=raw.get("BACKUP_DIR", "/var/lib/linux-ad-gpo/backups"),
            backup_max_mb=_int("BACKUP_MAX_MB", 100),
            backup_max_user_mb=_int("BACKUP_MAX_USER_MB", 200),
            backup_min_free_mb=_int("BACKUP_MIN_FREE_MB", 2048),
            wallpapers_dir=raw.get("WALLPAPERS_DIR", "/srv/samba/wallpapers"),
            thumb_cache_dir=raw.get("THUMB_CACHE_DIR", "/tmp/linux-ad-gpo-wp-thumbs"),
            audit_log_path=raw.get("AUDIT_LOG_PATH", "/var/log/linux-ad-gpo/audit.jsonl"),
            sam_ldb_path=raw.get("SAM_LDB_PATH", "/var/lib/samba/private/sam.ldb"),
            sysvol_gpo_dir=raw.get("SYSVOL_GPO_DIR", ""),
            locale=_clean_regional(raw.get("LOCALE"), "en_US.UTF-8"),
            timezone=_clean_regional(raw.get("TIMEZONE"), "UTC"),
            keymap_console=_clean_regional(raw.get("KEYMAP_CONSOLE"), "us"),
            keymap_x11=_clean_regional(raw.get("KEYMAP_X11"), "us"),
            require_token=_bool("GPO_API_REQUIRE_TOKEN", True),
        )
