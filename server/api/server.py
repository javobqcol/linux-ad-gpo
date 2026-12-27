# SPDX-License-Identifier: GPL-3.0-or-later
"""Core HTTP/HTTPS REST API server for linux-ad-gpo (Contract v1)."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import subprocess
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import CONTRACT_VERSION, PACKAGE_VERSION
from .ad_directory import ADDirectory, detect_image_content_type
from .atomic import sanitize_host
from .audit import AuditLogger
from .backup_store import BackupStore, StorageQuotaError
from .config import ServerConfig
from .extensions import ExtensionRegistry
from .gpo_engine import evaluate_from_sysvol
from .inventory import InventoryStore
from .password_service import PasswordService
from .tokens import TokenStore, role_satisfies
from .wallpapers import WallpaperStore

MAX_BODY_BYTES = 5 * 1024 * 1024


@dataclass
class AuthContext:
    actor: str
    role: str
    source_ip: str


class ApiContext:
    """Shared dependencies attached to the HTTP server instance."""

    def __init__(
        self,
        config: ServerConfig,
        *,
        directory: ADDirectory | None = None,
        tokens: TokenStore | None = None,
        inventory: InventoryStore | None = None,
        backups: BackupStore | None = None,
        wallpapers: WallpaperStore | None = None,
        extensions: ExtensionRegistry | None = None,
        audit: AuditLogger | None = None,
        password_service: PasswordService | None = None,
        allow_loopback_admin: bool = True,
    ) -> None:
        self.config = config
        self.directory = directory or ADDirectory(config.sam_ldb_path, domain=config.domain)
        self.tokens = tokens or TokenStore(config.tokens_dir)
        self.inventory = inventory or InventoryStore(config.inventory_dir)
        self.backups = backups or BackupStore(
            config.backup_dir,
            max_archive_bytes=max(1, config.backup_max_mb) * 1024 * 1024,
            max_user_bytes=max(0, config.backup_max_user_mb) * 1024 * 1024,
            min_free_bytes=max(0, config.backup_min_free_mb) * 1024 * 1024,
        )
        self.wallpapers = wallpapers or WallpaperStore(config.wallpapers_dir, config.thumb_cache_dir)
        self.extensions = extensions or ExtensionRegistry(config.extensions_dir)
        self.audit = audit or AuditLogger(config.audit_log_path)
        self.password_service = password_service or PasswordService(self.directory, domain=config.domain)
        self.allow_loopback_admin = allow_loopback_admin

    def samba_active(self) -> bool:
        if not self.directory.is_available():
            return False
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", "--quiet", "samba-ad-dc"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
            return proc.returncode == 0
        except Exception:
            return False


class LinuxAdGpoHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying an ApiContext."""

    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], context: ApiContext) -> None:
        self.api_ctx = context
        super().__init__(server_address, CoreApiHandler)


class CoreApiHandler(BaseHTTPRequestHandler):
    """HTTP request handler implementing Extension Contract v1."""

    server: LinuxAdGpoHTTPServer

    def _peer_ip(self) -> str:
        raw = self.client_address[0] if self.client_address else ""
        return str(raw).replace("::ffff:", "")

    def _is_loopback(self) -> bool:
        return self._peer_ip() in ("127.0.0.1", "::1")

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        blob: bytes,
        content_type: str,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def _authenticate(self, required_role: str | tuple[str, ...]) -> AuthContext | None:
        ctx = self.server.api_ctx
        peer = self._peer_ip()
        raw_token = (self.headers.get("X-API-Token") or "").strip()
        allowed_roles = (required_role,) if isinstance(required_role, str) else tuple(required_role)

        if raw_token:
            rec = ctx.tokens.authenticate(raw_token)
            if rec is None:
                ctx.audit.record(
                    action="auth.failed",
                    actor="unknown",
                    role="none",
                    target=self.path,
                    ok=False,
                    source_ip=peer,
                )
                self._send_json({"ok": False, "error": "unauthorized"}, 401)
                return None
            if not any(role_satisfies(rec.role, role) for role in allowed_roles):
                ctx.audit.record(
                    action="auth.forbidden",
                    actor=rec.token_id,
                    role=rec.role,
                    target=self.path,
                    ok=False,
                    source_ip=peer,
                    details={"required_role": allowed_roles[0] if len(allowed_roles) == 1 else list(allowed_roles)},
                )
                self._send_json({"ok": False, "error": "forbidden"}, 403)
                return None
            return AuthContext(actor=rec.token_id, role=rec.role, source_ip=peer)

        if ctx.allow_loopback_admin and self._is_loopback():
            return AuthContext(actor="loopback", role="admin", source_ip=peer)

        if not ctx.config.require_token and not ctx.tokens.has_any_enabled_tokens():
            return AuthContext(actor="anonymous", role=allowed_roles[0], source_ip=peer)

        self._send_json({"ok": False, "error": "unauthorized"}, 401)
        return None

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json({"ok": False, "error": "invalid_content_length"}, 400)
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json({"ok": False, "error": "payload_too_large"}, 413)
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json({"ok": False, "error": "invalid_json"}, 400)
            return None
        if not isinstance(parsed, dict):
            self._send_json({"ok": False, "error": "invalid_json"}, 400)
            return None
        return parsed

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        path = parsed.path
        ctx = self.server.api_ctx

        if path == "/api/v1/health":
            self._send_json({
                "ok": True,
                "contract_version": CONTRACT_VERSION,
                "version": PACKAGE_VERSION,
                "domain": ctx.config.domain,
                "dc_role": ctx.config.dc_role,
                "samba_active": ctx.samba_active(),
            })
            return

        if path == "/api/v1/extensions":
            auth = self._authenticate("extension:read")
            if not auth:
                return
            self._send_json({"ok": True, "extensions": ctx.extensions.list_extensions()})
            return

        if path == "/api/v1/gpo":
            auth = self._authenticate("agent")
            if not auth:
                return
            raw_host = qs.get("host", [""])[0]
            raw_user = qs.get("user", [""])[0]
            host = sanitize_host(raw_host)
            user_clean = str(raw_user or "").strip()
            comp = ctx.directory.resolve_computer(host)
            u_prin = ctx.directory.resolve_user(user_clean)
            result = evaluate_from_sysvol(
                sysvol_gpo_dir=ctx.config.sysvol_gpo_dir,
                host=host,
                user=user_clean,
                computer=comp,
                user_principal=u_prin,
            )
            result["host_quarantined"] = bool(comp.dn and not comp.enabled)
            photo_sha = ""
            if u_prin.dn:
                _, photo_sha = ctx.directory.get_user_photo(user_clean)
            result["user_photo_sha256"] = photo_sha
            self._send_json(result)
            return

        if path.startswith("/api/v1/users/") and path.endswith("/photo"):
            auth = self._authenticate(("agent", "extension:read"))
            if not auth:
                return
            raw_user = unquote(path[len("/api/v1/users/") : -len("/photo")]).strip("/")
            if not raw_user or "/" in raw_user:
                self._send_json({"ok": False, "error": "not_found"}, 404)
                return
            blob, sha = ctx.directory.get_user_photo(raw_user)
            if not blob:
                self._send_json({"ok": False, "error": "not_found"}, 404)
                return
            etag = f'"{sha}"'
            inm = (self.headers.get("If-None-Match") or "").strip()
            if inm and (inm == etag or inm == sha):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            self._send_bytes(blob, detect_image_content_type(blob), extra_headers={"ETag": etag})
            return

        if path.startswith("/api/v1/backup/"):
            auth = self._authenticate("agent")
            if not auth:
                return
            parts = [unquote(p) for p in path[len("/api/v1/backup/") :].split("/") if p]
            if len(parts) != 2:
                self._send_json({"ok": False, "error": "invalid_backup_path"}, 400)
                return
            try:
                res = ctx.backups.read_backup(parts[0], parts[1])
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
                return
            if res is None:
                self._send_json({"ok": False, "error": "not_found"}, 404)
                return
            blob, meta = res
            self._send_bytes(
                blob,
                "application/gzip",
                extra_headers={
                    "ETag": f'"{meta.get("sha256", "")}"',
                    "X-Backup-SHA256": str(meta.get("sha256", "")),
                    "X-Backup-Files": str(meta.get("file_count", 0)),
                },
            )
            return

        if path.startswith("/api/v1/wallpapers/"):
            auth = self._authenticate("agent")
            if not auth:
                return
            raw_name = unquote(path[len("/api/v1/wallpapers/") :])
            want_thumb = qs.get("thumb", ["0"])[0].lower() in ("1", "true", "yes")
            res = ctx.wallpapers.read_wallpaper(raw_name, thumb=want_thumb)
            if res is None:
                self._send_json({"ok": False, "error": "not_found"}, 404)
                return
            blob, ctype = res
            self._send_bytes(blob, ctype)
            return

        if path == "/api/v1/inventory":
            auth = self._authenticate("extension:read")
            if not auth:
                return
            self._send_json({"ok": True, "hosts": ctx.inventory.list_hosts()})
            return

        if path == "/api/v1/directory/ous":
            auth = self._authenticate("extension:read")
            if not auth:
                return
            self._send_json({"ok": True, "ous": ctx.directory.list_ous()})
            return

        if path == "/api/v1/directory/computers":
            auth = self._authenticate("extension:read")
            if not auth:
                return
            self._send_json({"ok": True, "computers": ctx.directory.list_computers()})
            return

        if path == "/api/v1/directory/groups":
            auth = self._authenticate("extension:read")
            if not auth:
                return
            include_sys = qs.get("include_system", ["0"])[0].lower() in ("1", "true", "yes")
            self._send_json({"ok": True, "groups": ctx.directory.list_groups(include_system=include_sys)})
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        ctx = self.server.api_ctx

        if path.startswith("/api/v1/backup/"):
            auth = self._authenticate("agent")
            if not auth:
                return
            parts = [unquote(p) for p in path[len("/api/v1/backup/") :].split("/") if p]
            if len(parts) != 2:
                self._send_json({"ok": False, "error": "invalid_backup_path"}, 400)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json({"ok": False, "error": "invalid_content_length"}, 400)
                return
            if length <= 0 or length > ctx.backups.max_archive_bytes:
                self._send_json({"ok": False, "error": "payload_too_large"}, 413)
                return
            blob = self.rfile.read(length)
            force = qs.get("force", ["0"])[0].lower() in ("1", "true", "yes")
            host = sanitize_host(self.headers.get("X-Client-Host", "") or "")
            try:
                meta = ctx.backups.save_backup(parts[0], parts[1], blob, host=host, force=force)
            except StorageQuotaError as exc:
                ctx.audit.record("backup.put", actor=auth.actor, role=auth.role, target=f"{parts[0]}/{parts[1]}", ok=False, source_ip=auth.source_ip, details={"error": str(exc)})
                self._send_json({"ok": False, "error": str(exc)}, 507)
                return
            except PermissionError as exc:
                ctx.audit.record("backup.put", actor=auth.actor, role=auth.role, target=f"{parts[0]}/{parts[1]}", ok=False, source_ip=auth.source_ip, details={"error": str(exc)})
                self._send_json({"ok": False, "error": str(exc)}, 409)
                return
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
                return
            ctx.audit.record(
                action="backup.put",
                actor=auth.actor,
                role=auth.role,
                target=f"{parts[0]}/{parts[1]}",
                ok=True,
                source_ip=auth.source_ip,
                details={"files": meta["file_count"], "bytes": meta["size"], "host": host},
            )
            self._send_json({"ok": True, **meta})
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        ctx = self.server.api_ctx

        if path == "/api/v1/inventory":
            auth = self._authenticate("agent")
            if not auth:
                return
            data = self._read_json_body()
            if data is None:
                return
            try:
                rec = ctx.inventory.upsert(data, peer_ip=auth.source_ip)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
                return
            ctx.audit.record(
                action="inventory.upsert",
                actor=auth.actor,
                role=auth.role,
                target=rec["host"],
                ok=True,
                source_ip=auth.source_ip,
                details={"active_user": rec.get("active_user", ""), "mac": rec.get("mac", "")},
            )
            self._send_json({"ok": True, "host": rec["host"], "mac": rec["mac"]})
            return

        if path == "/api/v1/password/preflight":
            data = self._read_json_body()
            if data is None:
                return
            payload, code = ctx.password_service.preflight(
                username=str(data.get("username") or ""),
                password=str(data.get("password") or ""),
                peer_ip=self._peer_ip(),
            )
            self._send_json(payload, code)
            return

        if path == "/api/v1/password/change":
            data = self._read_json_body()
            if data is None:
                return
            peer = self._peer_ip()
            payload, code = ctx.password_service.change_password(
                username=str(data.get("username") or ""),
                current_password=str(data.get("current_password") or ""),
                new_password=str(data.get("new_password") or ""),
                peer_ip=peer,
            )
            ctx.audit.record(
                action="password.change",
                actor=str(payload.get("username") or data.get("username") or "unknown"),
                role="user",
                target=str(payload.get("username") or data.get("username") or ""),
                ok=bool(payload.get("ok")),
                source_ip=peer,
                details={"status_code": code},
            )
            self._send_json(payload, code)
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def create_server(config: ServerConfig, context: ApiContext | None = None) -> LinuxAdGpoHTTPServer:
    """Build and optionally wrap the HTTP server with TLS."""
    ctx = context or ApiContext(config)
    httpd = LinuxAdGpoHTTPServer((config.bind_host, config.api_port), ctx)
    if config.tls_enabled and os.path.isfile(config.tls_cert) and os.path.isfile(config.tls_key):
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.load_cert_chain(certfile=config.tls_cert, keyfile=config.tls_key)
        httpd.socket = ssl_ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


def main() -> int:
    parser = argparse.ArgumentParser(description="linux-ad-gpo Core API server (Contract v1)")
    parser.add_argument("--config", default=None, help="Path to server.conf")
    args = parser.parse_args()

    cfg = ServerConfig.from_file(args.config)
    httpd = create_server(cfg)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
