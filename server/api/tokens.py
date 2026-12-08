# SPDX-License-Identifier: GPL-3.0-or-later
"""Role-scoped API token management (Contract v1 tokens.d/)."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from .atomic import write_json_atomic

VALID_ROLES = frozenset({"agent", "extension:read", "admin"})
TOKEN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def hash_token(plaintext: str) -> str:
    """Return lowercase SHA-256 hex digest of a plaintext token."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def role_satisfies(actual_role: str, required_role: str) -> bool:
    """Return True if actual_role grants required_role."""
    if actual_role == "admin":
        return True
    return actual_role == required_role


@dataclass(frozen=True)
class TokenRecord:
    """Metadata of a stored scoped token."""

    token_id: str
    role: str
    token_sha256: str
    enabled: bool = True
    created_at: str = ""


class TokenStore:
    """Reads and manages scoped token files under tokens.d/*.json."""

    def __init__(self, tokens_dir: str | Path) -> None:
        self.tokens_dir = Path(tokens_dir)

    def load_all(self) -> list[TokenRecord]:
        records: list[TokenRecord] = []
        if not self.tokens_dir.is_dir():
            return records
        for path in sorted(self.tokens_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                role = str(data.get("role") or "").strip()
                digest = str(data.get("token_sha256") or "").strip().lower()
                tid = str(data.get("id") or path.stem).strip()
                if role not in VALID_ROLES or len(digest) != 64:
                    continue
                records.append(
                    TokenRecord(
                        token_id=tid,
                        role=role,
                        token_sha256=digest,
                        enabled=bool(data.get("enabled", True)),
                        created_at=str(data.get("created_at") or ""),
                    )
                )
            except Exception:
                continue
        return records

    def has_any_enabled_tokens(self) -> bool:
        return any(r.enabled for r in self.load_all())

    def authenticate(self, plaintext: str | None) -> TokenRecord | None:
        """Authenticate a plaintext X-API-Token using constant-time digest comparison."""
        raw = (plaintext or "").strip()
        if not raw:
            return None
        candidate = hash_token(raw)
        matched: TokenRecord | None = None
        for rec in self.load_all():
            if not rec.enabled:
                continue
            if hmac.compare_digest(candidate, rec.token_sha256):
                matched = rec
        return matched

    def create_token(self, token_id: str, role: str, plaintext: str | None = None) -> tuple[TokenRecord, str]:
        """Create and persist a new scoped token; returns (record, plaintext)."""
        clean_id = token_id.strip().lower()
        if not TOKEN_ID_RE.match(clean_id):
            raise ValueError(f"Invalid token id: {token_id!r}")
        if role not in VALID_ROLES:
            raise ValueError(f"Invalid role: {role!r} (expected one of {sorted(VALID_ROLES)})")
        secret_val = plaintext.strip() if plaintext else secrets.token_hex(24)
        if len(secret_val) < 16:
            raise ValueError("Token plaintext must be at least 16 characters")
        created_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        digest = hash_token(secret_val)
        payload = {
            "id": clean_id,
            "role": role,
            "token_sha256": digest,
            "created_at": created_at,
            "enabled": True,
        }
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.tokens_dir / f"{clean_id}.json", payload, mode=0o640)
        return TokenRecord(clean_id, role, digest, True, created_at), secret_val

    def revoke_token(self, token_id: str) -> bool:
        """Disable an existing token without deleting its audit trail."""
        clean_id = token_id.strip().lower()
        if not TOKEN_ID_RE.match(clean_id):
            return False
        path = self.tokens_dir / f"{clean_id}.json"
        if not path.is_file():
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
        data["enabled"] = False
        write_json_atomic(path, data, mode=0o640)
        return True
