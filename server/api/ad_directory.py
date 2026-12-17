# SPDX-License-Identifier: GPL-3.0-or-later
"""Active Directory directory reader backed by Samba sam.ldb (with TTL cache)."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

SYSTEM_GROUPS = frozenset({
    "domain users",
    "domain admins",
    "domain guests",
    "domain computers",
    "domain controllers",
    "enterprise admins",
    "schema admins",
    "administrators",
    "users",
    "guests",
    "dnsadmins",
    "dnsupdateproxy",
    "group policy creator owners",
    "cert publishers",
    "ras and ias servers",
    "allowed rodc password replication group",
    "denied rodc password replication group",
    "read-only domain controllers",
    "enterprise read-only domain controllers",
    "cloneable domain controllers",
    "protected users",
    "key admins",
    "enterprise key admins",
    "account operators",
    "backup operators",
    "print operators",
    "server operators",
    "incoming forest trust builders",
    "performance log users",
    "performance monitor users",
    "pre-windows 2000 compatible access",
    "remote desktop users",
    "replicator",
    "terminal server license servers",
    "windows authorization access group",
    "iis_iusrs",
    "distributed com users",
    "cryptographic operators",
    "event log readers",
    "certificate service dcom access",
    "rds remote access servers",
    "rds endpoint servers",
    "rds management servers",
    "hyper-v administrators",
    "access control assistance operators",
    "remote management users",
    "storage replica administrators",
})


def ldap_escape(val: str) -> str:
    """Escape RFC 4515 special characters for LDAP filters."""
    out = str(val or "")
    for ch, esc in (
        ("\\", "\\5c"),
        ("*", "\\2a"),
        ("(", "\\28"),
        (")", "\\29"),
        ("\x00", "\\00"),
    ):
        out = out.replace(ch, esc)
    return out


def parse_ldif(text: str) -> list[dict[str, list[str]]]:
    """Parse ldbsearch LDIF output including folded lines and base64 (::) values."""
    unfolded: list[str] = []
    for raw_line in text.splitlines():
        if raw_line.startswith(" ") and unfolded:
            unfolded[-1] += raw_line[1:]
        else:
            unfolded.append(raw_line)

    records: list[dict[str, list[str]]] = []
    cur: dict[str, list[str]] = {}
    for line in unfolded:
        if not line.strip():
            if cur:
                records.append(cur)
                cur = {}
            continue
        if line.startswith("#") or line.startswith("ref:"):
            continue
        if ":: " in line:
            key, b64 = line.split(":: ", 1)
            try:
                val = base64.b64decode(b64.strip()).decode("utf-8", errors="replace")
            except Exception:
                val = b64.strip()
        elif ": " in line:
            key, val = line.split(": ", 1)
        elif line.endswith(":"):
            key, val = line[:-1], ""
        else:
            continue
        cur.setdefault(key.strip().lower(), []).append(val.strip())
    if cur:
        records.append(cur)
    return records


def parse_ldif_binary(text: str, attr: str) -> bytes | None:
    """Extract raw binary value for a single LDIF attribute (preserving :: base64 bytes)."""
    target = attr.strip().lower()
    if not target or not text:
        return None
    unfolded: list[str] = []
    for raw_line in text.splitlines():
        if raw_line.startswith(" ") and unfolded:
            unfolded[-1] += raw_line[1:]
        else:
            unfolded.append(raw_line)
    for line in unfolded:
        if not line or line.startswith("#") or line.startswith("ref:"):
            continue
        if ":: " in line:
            key, b64 = line.split(":: ", 1)
            if key.strip().lower() == target:
                try:
                    raw = base64.b64decode(b64.strip())
                    return raw if raw else None
                except Exception:
                    return None
        elif ": " in line:
            key, val = line.split(": ", 1)
            if key.strip().lower() == target:
                raw = val.encode("utf-8")
                return raw if raw else None
    return None


def detect_image_content_type(blob: bytes) -> str:
    """Detect JPEG/PNG content type from magic bytes."""
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return "application/octet-stream"


def rel_dn(dn: str, base_dn: str) -> str:
    """Strip the base_dn suffix from a Distinguished Name."""
    if not dn or not base_dn:
        return dn or ""
    suffix = "," + base_dn
    if dn.lower().endswith(suffix.lower()):
        return dn[: -len(suffix)]
    return dn


def parent_of_dn(dn: str) -> str:
    """Return the immediate parent DN."""
    if not dn or "," not in dn:
        return ""
    return dn.split(",", 1)[1]


def extract_rdn_value(dn: str) -> str:
    """Return the value of the first RDN component (e.g. 'CN=Alice,OU=...' -> 'Alice')."""
    first = (dn or "").split(",", 1)[0]
    if "=" in first:
        return first.split("=", 1)[1].strip()
    return first.strip()


def extract_ancestor_ous(dn: str, base_dn: str) -> list[str]:
    """Return ordered ancestor OU relative DNs from root OU to leaf OU (lowercase).

    Example:
        dn='CN=PC-01,OU=Lab1,OU=Workstations,DC=ad,DC=example,DC=internal'
        base_dn='DC=ad,DC=example,DC=internal'
        -> ['ou=workstations', 'ou=lab1,ou=workstations']
    """
    rdn = rel_dn(dn, base_dn)
    if not rdn:
        return []
    parts = [p.strip() for p in rdn.split(",") if p.strip()]
    # Drop the object's own RDN (first component, e.g., CN=PC-01)
    container_parts = parts[1:]
    # Only keep OU= components (ignore CN=Users, CN=Computers, etc.)
    ou_parts = [p for p in container_parts if p.upper().startswith("OU=")]
    if not ou_parts:
        return []
    # Build from outermost (root OU) to innermost (leaf OU)
    ancestors: list[str] = []
    acc: list[str] = []
    for part in reversed(ou_parts):
        acc.insert(0, part.lower())
        ancestors.append(",".join(acc))
    return ancestors


@dataclass(frozen=True)
class ADPrincipal:
    """Resolved Active Directory computer or user principal."""

    name: str
    dn: str = ""
    ancestor_ous: list[str] = field(default_factory=list)
    groups: set[str] = field(default_factory=set)
    enabled: bool = True


class ADDirectory:
    """Read-only Active Directory directory lookup using Samba sam.ldb."""

    def __init__(
        self,
        sam_ldb_path: str = "/var/lib/samba/private/sam.ldb",
        domain: str = "",
        cache_ttl: float = 30.0,
        runner: Callable[[list[str]], str] | None = None,
    ) -> None:
        self.sam_ldb_path = sam_ldb_path
        self.domain = domain.strip().lower()
        self.cache_ttl = max(0.0, float(cache_ttl))
        self._runner = runner or self._run_ldbsearch
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[float, object]] = {}

    def _run_ldbsearch(self, args: list[str]) -> str:
        if not os.path.exists(self.sam_ldb_path):
            return ""
        cmd = ["ldbsearch", "-H", self.sam_ldb_path, *args]
        proc = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
            env={**os.environ, "LC_ALL": "C.UTF-8"},
        )
        return proc.stdout if proc.returncode == 0 else ""

    def _search(
        self,
        ldap_filter: str,
        attrs: Iterable[str],
        *,
        base_dn: str | None = None,
        scope: str | None = None,
    ) -> list[dict[str, list[str]]]:
        args: list[str] = []
        if base_dn is not None:
            args += ["-b", base_dn]
        if scope:
            args += ["-s", scope]
        args.append(ldap_filter)
        args.extend(attrs)
        return parse_ldif(self._runner(args))

    def _get_cached(self, key: str, loader: Callable[[], object], *, ttl: float | None = None) -> object:
        now = time.monotonic()
        eff_ttl = self.cache_ttl if ttl is None else min(self.cache_ttl, max(0.0, float(ttl)))
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and (now - hit[0]) < eff_ttl:
                return hit[1]
        value = loader()
        with self._lock:
            self._cache[key] = (now, value)
        return value

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def is_available(self) -> bool:
        return os.path.exists(self.sam_ldb_path)

    def get_base_dn(self) -> str:
        def _load() -> str:
            recs = self._search("(objectClass=*)", ["defaultNamingContext"], base_dn="", scope="base")
            for rec in recs:
                vals = rec.get("defaultnamingcontext")
                if vals and vals[0]:
                    return vals[0]
            if self.domain:
                return ",".join(f"DC={part}" for part in self.domain.split(".") if part)
            return ""

        return str(self._get_cached("base_dn", _load))

    def _resolve_recursive_groups(self, member_of_dns: list[str], base_dn: str, max_depth: int = 8) -> set[str]:
        groups: set[str] = set()
        visited: set[str] = set()
        frontier = list(member_of_dns)
        depth = 0
        while frontier and depth < max_depth:
            next_frontier: list[str] = []
            for gdn in frontier:
                gdn_low = gdn.lower()
                if gdn_low in visited:
                    continue
                visited.add(gdn_low)
                cn = extract_rdn_value(gdn).lower()
                if cn:
                    groups.add(cn)
                recs = self._search("(objectClass=group)", ["memberOf", "sAMAccountName"], base_dn=gdn, scope="base")
                for rec in recs:
                    sam = (rec.get("samaccountname") or [""])[0].strip().lower()
                    if sam:
                        groups.add(sam)
                    for parent_gdn in rec.get("memberof", []):
                        if parent_gdn.lower() not in visited:
                            next_frontier.append(parent_gdn)
            frontier = next_frontier
            depth += 1
        return groups

    def _resolve_primary_group_dn(self, object_sid: str, primary_group_id: str, base_dn: str) -> str:
        """Resolve an AD principal's primaryGroupID (e.g. 513=Domain Users, 515=Domain Computers) to its group DN.

        Active Directory omits a principal's primary group from its 'memberOf' attribute,
        so GPO links targeting 'Domain Users' or 'Domain Computers' require resolving
        '<domainSID>-<primaryGroupID>'.
        """
        sid = str(object_sid or "").strip()
        pgid = str(primary_group_id or "").strip()
        if not sid or not pgid.isdigit() or "-" not in sid:
            return ""
        group_sid = f"{sid.rsplit('-', 1)[0]}-{pgid}"

        def _load() -> str:
            recs = self._search(
                f"(&(objectClass=group)(objectSid={ldap_escape(group_sid)}))",
                ["dn"],
                base_dn=base_dn or None,
            )
            if recs:
                return (recs[0].get("dn") or [""])[0]
            return ""

        return str(self._get_cached(f"primary_group:{group_sid}", _load))

    def resolve_computer(self, host: str) -> ADPrincipal:
        clean_host = str(host or "").split(".", 1)[0].strip().lower()
        if not clean_host or clean_host == "unknown":
            return ADPrincipal(name="")

        def _load() -> ADPrincipal:
            base_dn = self.get_base_dn()
            sam_esc = ldap_escape(f"{clean_host}$")
            cn_esc = ldap_escape(clean_host)
            recs = self._search(
                f"(&(objectClass=computer)(|(sAMAccountName={sam_esc})(cn={cn_esc})))",
                ["dn", "cn", "sAMAccountName", "memberOf", "primaryGroupID", "objectSid", "userAccountControl"],
                base_dn=base_dn or None,
            )
            if not recs:
                return ADPrincipal(name=clean_host)
            rec = recs[0]
            dn = (rec.get("dn") or [""])[0]
            try:
                uac = int((rec.get("useraccountcontrol") or ["0"])[0])
            except ValueError:
                uac = 0
            is_enabled = not bool(uac & 0x0002)
            ous = extract_ancestor_ous(dn, base_dn)
            member_of = list(rec.get("memberof", []))
            pg_dn = self._resolve_primary_group_dn(
                (rec.get("objectsid") or [""])[0],
                (rec.get("primarygroupid") or [""])[0],
                base_dn,
            )
            if pg_dn:
                member_of.append(pg_dn)
            groups = self._resolve_recursive_groups(member_of, base_dn)
            return ADPrincipal(name=clean_host, dn=dn, ancestor_ous=ous, groups=groups, enabled=is_enabled)

        return self._get_cached(f"computer:{clean_host}", _load)  # type: ignore[return-value]

    def resolve_user(self, username: str) -> ADPrincipal:
        clean_user = str(username or "").split("\\")[-1].split("@")[0].strip().lower()
        if not clean_user or clean_user in ("root", "unknown", "none", "no_session"):
            return ADPrincipal(name="")

        def _load() -> ADPrincipal:
            base_dn = self.get_base_dn()
            u_esc = ldap_escape(clean_user)
            recs = self._search(
                f"(&(objectClass=user)(!(objectClass=computer))(sAMAccountName={u_esc}))",
                ["dn", "sAMAccountName", "memberOf", "primaryGroupID", "objectSid"],
                base_dn=base_dn or None,
            )
            if not recs:
                return ADPrincipal(name=clean_user)
            rec = recs[0]
            dn = (rec.get("dn") or [""])[0]
            ous = extract_ancestor_ous(dn, base_dn)
            member_of = list(rec.get("memberof", []))
            pg_dn = self._resolve_primary_group_dn(
                (rec.get("objectsid") or [""])[0],
                (rec.get("primarygroupid") or [""])[0],
                base_dn,
            )
            if pg_dn:
                member_of.append(pg_dn)
            groups = self._resolve_recursive_groups(member_of, base_dn)
            return ADPrincipal(name=clean_user, dn=dn, ancestor_ous=ous, groups=groups)

        return self._get_cached(f"user:{clean_user}", _load)  # type: ignore[return-value]

    def get_user_photo(self, username: str) -> tuple[bytes | None, str]:
        """Return (raw_bytes, sha256_hex) for AD user's thumbnailPhoto, or (None, '')."""
        clean_user = str(username or "").split("\\")[-1].split("@")[0].strip().lower()
        if not clean_user or clean_user in ("root", "unknown", "none", "no_session"):
            return None, ""

        def _load() -> tuple[bytes | None, str]:
            base_dn = self.get_base_dn()
            u_esc = ldap_escape(clean_user)
            args: list[str] = []
            if base_dn:
                args += ["-b", base_dn]
            args += [
                f"(&(objectClass=user)(!(objectClass=computer))(sAMAccountName={u_esc}))",
                "thumbnailPhoto",
            ]
            blob = parse_ldif_binary(self._runner(args), "thumbnailPhoto")
            if not blob:
                return None, ""
            return blob, hashlib.sha256(blob).hexdigest()

        return self._get_cached(f"user_photo:{clean_user}", _load, ttl=5.0)  # type: ignore[return-value]

    def list_ous(self) -> list[dict[str, object]]:
        def _load() -> list[dict[str, object]]:
            base_dn = self.get_base_dn()
            recs = self._search(
                "(objectClass=organizationalUnit)",
                ["dn", "ou", "description"],
                base_dn=base_dn or None,
            )
            ous: list[dict[str, object]] = []
            for rec in recs:
                dn = (rec.get("dn") or [""])[0]
                if not dn:
                    continue
                rdn = rel_dn(dn, base_dn)
                name = (rec.get("ou") or [extract_rdn_value(dn)])[0]
                if name.lower() == "domain controllers":
                    continue
                parts = [p for p in rdn.split(",") if p]
                ous.append({
                    "dn": dn,
                    "rel_dn": rdn,
                    "parent_dn": parent_of_dn(dn),
                    "name": name,
                    "description": (rec.get("description") or [""])[0],
                    "depth": max(0, len(parts) - 1),
                })
            ous.sort(key=lambda o: (list(reversed(str(o["rel_dn"]).lower().split(","))), str(o["name"]).lower()))
            return ous

        return self._get_cached("ous", _load)  # type: ignore[return-value]

    def list_computers(self) -> list[dict[str, object]]:
        def _load() -> list[dict[str, object]]:
            base_dn = self.get_base_dn()
            recs = self._search(
                "(&(objectCategory=computer)(objectClass=computer))",
                ["dn", "cn", "sAMAccountName", "dNSHostName", "operatingSystem", "userAccountControl"],
                base_dn=base_dn or None,
            )
            computers: list[dict[str, object]] = []
            for rec in recs:
                dn = (rec.get("dn") or [""])[0]
                if not dn:
                    continue
                sam = (rec.get("samaccountname") or [""])[0]
                name = (rec.get("cn") or [sam.rstrip("$")])[0]
                try:
                    uac = int((rec.get("useraccountcontrol") or ["0"])[0] or "0")
                except ValueError:
                    uac = 0
                p_dn = parent_of_dn(dn)
                computers.append({
                    "name": name,
                    "sam": sam,
                    "dn": dn,
                    "ou_dn": p_dn,
                    "ou_rel": rel_dn(p_dn, base_dn),
                    "dns_host": (rec.get("dnshostname") or [""])[0],
                    "os": (rec.get("operatingsystem") or [""])[0],
                    "enabled": not bool(uac & 2),
                    "is_dc": "ou=domain controllers" in dn.lower(),
                })
            computers.sort(key=lambda c: str(c["name"]).lower())
            return computers

        return self._get_cached("computers", _load)  # type: ignore[return-value]

    def list_groups(self, include_system: bool = False) -> list[dict[str, object]]:
        def _load() -> list[dict[str, object]]:
            base_dn = self.get_base_dn()
            recs = self._search(
                "(objectClass=group)",
                ["dn", "cn", "sAMAccountName", "description", "member"],
                base_dn=base_dn or None,
            )
            groups: list[dict[str, object]] = []
            for rec in recs:
                dn = (rec.get("dn") or [""])[0]
                name = (rec.get("cn") or rec.get("samaccountname") or [""])[0]
                if not dn or not name:
                    continue
                p_dn = parent_of_dn(dn)
                is_sys = name.lower() in SYSTEM_GROUPS or p_dn.lower().startswith("cn=builtin")
                if is_sys and not include_system:
                    continue
                members = sorted({extract_rdn_value(m) for m in rec.get("member", []) if m}, key=str.lower)
                groups.append({
                    "name": name,
                    "dn": dn,
                    "ou_rel": rel_dn(p_dn, base_dn),
                    "description": (rec.get("description") or [""])[0],
                    "members": members,
                    "is_system": is_sys,
                })
            groups.sort(key=lambda g: str(g["name"]).lower())
            return groups

        return self._get_cached(f"groups:{include_system}", _load)  # type: ignore[return-value]
