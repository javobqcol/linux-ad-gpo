#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Administrative backend for the neutral 'ad-directory' Cockpit plugin (linux-ad-gpo).

Manages Active Directory users, allowed workstations (userWorkstations), CSV/spreadsheet
bulk import, groups, Organizational Units (OUs), computers, and domain password policy
directly against Samba 4 AD DC (sam.ldb + samba-tool), recording mutations in audit.jsonl.
"""

from __future__ import annotations

import base64
import csv
import datetime
import io
import json
import os
import re
import secrets
import subprocess
import sys
import unicodedata
from pathlib import Path

SAM_LDB = "/var/lib/samba/private/sam.ldb"
AUDIT_LOG = "/var/log/linux-ad-gpo/audit.jsonl"
INVENTORY_DIR = "/var/lib/linux-ad-gpo/inventory"
UF_DONT_EXPIRE_PASSWD = 0x10000

PROTECTED_USERS = frozenset({"administrator", "guest", "krbtgt"})

PROTECTED_GROUPS = frozenset({
    "domain admins", "domain users", "domain computers", "domain controllers",
    "domain guests", "enterprise admins", "schema admins", "administrators",
    "users", "guests", "dnsadmins", "dnsupdateproxy",
    "group policy creator owners", "cert publishers", "ras and ias servers",
    "allowed rodc password replication group", "denied rodc password replication group",
    "read-only domain controllers", "enterprise read-only domain controllers",
    "cloneable domain controllers", "protected users", "key admins",
    "enterprise key admins", "account operators", "backup operators",
    "print operators", "server operators", "incoming forest trust builders",
    "performance log users", "performance monitor users",
    "pre-windows 2000 compatible access", "remote desktop users", "replicator",
    "terminal server license servers", "windows authorization access group",
    "iis_iusrs", "distributed com users", "cryptographic operators",
    "event log readers", "certificate service dcom access",
    "rds remote access servers", "rds endpoint servers", "rds management servers",
    "hyper-v administrators", "access control assistance operators",
    "remote management users", "storage replica administrators",
})

SYSTEM_GROUP_NAMES = PROTECTED_GROUPS - {"domain users", "domain admins"}

USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{1,20}$")
GROUP_RE = re.compile(r"^[a-zA-Z0-9 ._-]{1,64}$")
OU_NAME_RE = re.compile(r"^[a-zA-Z0-9 áéíóúÁÉÍÓÚñÑ._-]{1,64}$")
WORKSTATION_RE = re.compile(r"^[a-zA-Z0-9_-]{1,15}$")
UNIX_PATH_RE = re.compile(r"^/[a-zA-Z0-9._/@+-]+$")
RFC2307_MIN_ID = 10000
RFC2307_MAX_ID = 2147483647
THUMBNAIL_PHOTO_MAX_BYTES = 100_000

SIMPLE_WORDS = (
    "amber", "atlas", "birch", "cedar", "cloud", "coral", "delta", "ember",
    "fjord", "globe", "grove", "haven", "ivory", "maple", "north", "ocean",
    "olive", "orbit", "pearl", "pine", "plaza", "quartz", "ridge", "river",
    "robin", "solar", "spark", "stone", "storm", "terra", "trail", "valley",
)

HEADER_MAP = {
    "username": "username", "user": "username", "login": "username", "account": "username",
    "usuario": "username", "cuenta": "username",
    "given_name": "given_name", "first_name": "given_name", "nombre": "given_name", "nombres": "given_name",
    "surname": "surname", "last_name": "surname", "apellido": "surname", "apellidos": "surname",
    "full_name": "full_name", "nombre_completo": "full_name", "name": "full_name",
    "password": "password", "clave": "password", "contrasena": "password",
    "ou": "ou", "organizational_unit": "ou", "unidad": "ou", "unidad_organizativa": "ou",
    "group": "groups", "groups": "groups", "grupo": "groups", "grupos": "groups",
    "workstation": "workstations", "workstations": "workstations", "host": "workstations",
    "pc": "workstations", "estacion": "workstations", "estaciones": "workstations", "equipo": "workstations",
    "mail": "mail", "email": "mail", "correo": "mail",
    "description": "description", "descripcion": "description",
}


def audit_record(action: str, target: str = "", ok_flag: bool = True, details: dict | None = None) -> None:
    actor = os.environ.get("SUDO_USER") or os.environ.get("USER") or "cockpit-admin"
    entry = {
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "action": f"ad.{action}",
        "actor": actor,
        "role": "admin",
        "target": target,
        "ok": bool(ok_flag),
        "source_ip": "127.0.0.1",
    }
    if details:
        entry["details"] = details
    try:
        p = Path(AUDIT_LOG)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        pass


def ok(data: dict | None = None) -> None:
    out = {"ok": True}
    if data:
        out.update(data)
    print(json.dumps(out, ensure_ascii=False), flush=True)
    sys.exit(0)


def fail(msg: str, details: str | None = None, code: int = 0) -> None:
    out = {"ok": False, "error": str(msg)}
    if details:
        out["details"] = str(details)
    print(json.dumps(out, ensure_ascii=False), flush=True)
    sys.exit(code)


def run_cmd(cmd: list[str], input_text: str | None = None, check: bool = False) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        capture_output=True,
        env={**os.environ, "LC_ALL": "C.UTF-8"},
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(err or f"Command failed ({proc.returncode}): {' '.join(cmd[:3])}")
    return proc


def read_payload() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        fail(f"Invalid JSON payload: {exc}")
        return {}


def is_protected_user(username: str) -> bool:
    low = (username or "").strip().lower()
    return low in PROTECTED_USERS or low.startswith("dns-")


def is_protected_group(name: str) -> bool:
    return (name or "").strip().lower() in PROTECTED_GROUPS


def strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def slugify_token(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", strip_accents(text).lower())


def generate_ad_password(policy: dict | None = None, length: int = 12) -> str:
    pol = policy if isinstance(policy, dict) else {}
    min_len = max(6, int(pol.get("min_length", 8) or 8))
    if pol.get("complexity") == "off":
        word = secrets.choice(SIMPLE_WORDS)
        num = str(secrets.randbelow(90) + 10)
        pw = f"{word}{num}"
        while len(pw) < min_len:
            pw += str(secrets.randbelow(10))
        return pw

    target_len = min(32, max(12, min_len, int(length)))
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lower = "abcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    syms = "@#%*+-_="
    all_chars = upper + lower + digits + syms
    chars = [
        secrets.choice(upper),
        secrets.choice(lower),
        secrets.choice(digits),
        secrets.choice(syms),
    ] + [secrets.choice(all_chars) for _ in range(target_len - 4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def parse_ldif(text: str) -> list[dict[str, list[str]]]:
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


def ldb_search(ldap_filter: str, attrs: list[str], base_dn: str | None = None, scope: str | None = None) -> list[dict[str, list[str]]]:
    if not os.path.exists(SAM_LDB):
        return []
    cmd = ["ldbsearch", "-H", SAM_LDB]
    if base_dn is not None:
        cmd += ["-b", base_dn]
    if scope:
        cmd += ["-s", scope]
    cmd.append(ldap_filter)
    cmd += list(attrs)
    proc = run_cmd(cmd)
    return parse_ldif(proc.stdout) if proc.returncode == 0 else []


def get_base_dn() -> str:
    if os.path.exists(SAM_LDB):
        for r in ldb_search("(objectClass=*)", ["defaultNamingContext"], base_dn="", scope="base"):
            vals = r.get("defaultnamingcontext")
            if vals:
                return vals[0]
    if os.path.exists("/etc/samba/smb.conf"):
        with open("/etc/samba/smb.conf", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"^\s*realm\s*=\s*(\S+)", line, re.IGNORECASE)
                if m:
                    return ",".join(f"DC={p}" for p in m.group(1).strip().lower().split(".") if p)
    return ""


def base_dn_to_domain(base_dn: str) -> str:
    return ".".join(p.split("=", 1)[1] for p in base_dn.split(",") if p.upper().startswith("DC=")).lower()


def rel_dn(dn: str, base_dn: str) -> str:
    if not dn or not base_dn:
        return dn or ""
    suffix = "," + base_dn
    return dn[: -len(suffix)] if dn.lower().endswith(suffix.lower()) else dn


def parent_of_dn(dn: str) -> str:
    return dn.split(",", 1)[1] if dn and "," in dn else ""


def extract_cn(dn: str) -> str:
    first = (dn or "").split(",", 1)[0]
    return first.split("=", 1)[1] if "=" in first else first


def ldap_escape(val: str) -> str:
    s = str(val or "")
    for ch, esc in (("\\", "\\5c"), ("*", "\\2a"), ("(", "\\28"), (")", "\\29"), ("\x00", "\\00")):
        s = s.replace(ch, esc)
    return s


def parse_rfc2307_id(raw, field_name: str = "ID") -> int | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name}: must be an integer.") from exc
    if val < 1000 or val > RFC2307_MAX_ID:
        raise ValueError(f"Invalid {field_name}: must be between 1000 and {RFC2307_MAX_ID}.")
    return val


def validate_unix_path(raw: str | None, field_name: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if not UNIX_PATH_RE.match(val) or ".." in val:
        raise ValueError(f"Invalid {field_name}: '{val}' (must be an absolute POSIX path).")
    return val


def next_rfc2307_id(existing_ids, floor: int = RFC2307_MIN_ID) -> int:
    used = {int(x) for x in existing_ids if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
    cand = max(floor, (max(used) + 1) if used else floor)
    while cand in used:
        cand += 1
    return cand


def get_nis_domain(base_dn: str = "") -> str:
    if os.path.exists("/etc/samba/smb.conf"):
        with open("/etc/samba/smb.conf", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"^\s*workgroup\s*=\s*(\S+)", line, re.IGNORECASE)
                if m:
                    return m.group(1).strip().lower()
    dom = base_dn_to_domain(base_dn)
    return dom.split(".", 1)[0] if dom else "domain"


def compute_rfc2307_summary(users: list[dict], groups: list[dict]) -> dict:
    user_uids = [u["uid_number"] for u in users if isinstance(u.get("uid_number"), int)]
    group_gids = [g["gid_number"] for g in groups if isinstance(g.get("gid_number"), int)]
    du_gid = next((g["gid_number"] for g in groups if g.get("name", "").lower() == "domain users" and isinstance(g.get("gid_number"), int)), None)
    return {
        "next_uid": next_rfc2307_id(user_uids),
        "next_gid": next_rfc2307_id(group_gids),
        "domain_users_gid": du_gid or RFC2307_MIN_ID,
    }
def normalize_workstations(raw) -> list[str]:
    if raw is None:
        return []
    tokens = []
    if isinstance(raw, list):
        for item in raw:
            tokens.extend(re.split(r"[,;|\s]+", str(item or "")))
    else:
        tokens = re.split(r"[,;|\s]+", str(raw))
    seen: set[str] = set()
    out: list[str] = []
    for tok in tokens:
        t = tok.strip().rstrip("$").upper()
        if not t:
            continue
        if not WORKSTATION_RE.match(t):
            raise ValueError(f"Invalid workstation name: '{t}' (e.g. WKST-05)")
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def set_ldb_attr(dn: str, attr: str, value: str | None) -> None:
    lines = [f"dn: {dn}", "changetype: modify"]
    if value is None or value == "":
        lines.append(f"delete: {attr}")
    else:
        b64 = base64.b64encode(str(value).encode("utf-8")).decode("ascii")
        lines += [f"replace: {attr}", f"{attr}:: {b64}"]
    proc = run_cmd(["ldbmodify", "-H", SAM_LDB], input_text="\n".join(lines) + "\n")
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        if value in (None, "") and ("No such attribute" in err or "ERR_NO_SUCH_ATTRIBUTE" in err):
            return
        raise RuntimeError(f"Failed updating {attr} on {dn}: {err}")


def parse_ldif_binary(text: str, attr: str) -> bytes | None:
    """Extract raw binary bytes for a single LDIF attribute (preserving :: base64)."""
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


def detect_photo_mime(blob: bytes) -> str:
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return ""


def validate_photo_b64(raw_b64: str) -> bytes:
    """Decode and validate a JPEG/PNG thumbnailPhoto payload (<= 100 KB AD limit)."""
    s = str(raw_b64 or "").strip()
    if s.lower().startswith("data:") and "," in s:
        s = s.split(",", 1)[1].strip()
    s = re.sub(r"\s+", "", s)
    if not s:
        raise ValueError("Empty photo payload.")
    try:
        blob = base64.b64decode(s, validate=True)
    except Exception as exc:
        raise ValueError("Invalid base64 image payload.") from exc
    if not blob:
        raise ValueError("Empty photo payload.")
    if len(blob) > THUMBNAIL_PHOTO_MAX_BYTES:
        raise ValueError(f"Photo exceeds AD thumbnailPhoto limit ({len(blob)} > {THUMBNAIL_PHOTO_MAX_BYTES} bytes).")
    if not detect_photo_mime(blob):
        raise ValueError("Photo must be a valid JPEG or PNG image.")
    return blob


def set_ldb_binary_attr(dn: str, attr: str, blob: bytes | None) -> None:
    """Write or delete a binary LDAP attribute (e.g. thumbnailPhoto) via RFC 2849 folded LDIF."""
    lines = [f"dn: {dn}", "changetype: modify"]
    if not blob:
        lines.append(f"delete: {attr}")
    else:
        b64 = base64.b64encode(blob).decode("ascii")
        first_chunk = 74 - len(attr) - 3
        first_chunk = max(20, first_chunk)
        lines.append(f"replace: {attr}")
        lines.append(f"{attr}:: {b64[:first_chunk]}")
        for idx in range(first_chunk, len(b64), 75):
            lines.append(" " + b64[idx : idx + 75])
    proc = run_cmd(["ldbmodify", "-H", SAM_LDB], input_text="\n".join(lines) + "\n")
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        if not blob and ("No such attribute" in err or "ERR_NO_SUCH_ATTRIBUTE" in err):
            return
        raise RuntimeError(f"Failed updating {attr} on {dn}: {err}")


def get_user_photo_b64(username: str, base_dn: str) -> tuple[str | None, str]:
    """Fetch a single user's AD thumbnailPhoto as (base64_str, mime_type)."""
    u_esc = ldap_escape(username.strip())
    if not u_esc:
        return None, ""
    cmd = ["ldbsearch", "-H", SAM_LDB]
    if base_dn:
        cmd += ["-b", base_dn]
    cmd += [
        f"(&(objectCategory=person)(objectClass=user)(!(objectClass=computer))(sAMAccountName={u_esc}))",
        "thumbnailPhoto",
    ]
    proc = run_cmd(cmd)
    if proc.returncode != 0:
        return None, ""
    blob = parse_ldif_binary(proc.stdout, "thumbnailPhoto")
    if not blob:
        return None, ""
    mime = detect_photo_mime(blob) or "image/jpeg"
    return base64.b64encode(blob).decode("ascii"), mime


def get_password_policy() -> dict:
    policy = {
        "min_length": 8,
        "complexity": "on",
        "max_pwd_age": 90,
        "min_pwd_age": 1,
        "history_length": 12,
        "lockout_threshold": 5,
        "profile": "custom",
        "raw": "",
    }
    proc = run_cmd(["samba-tool", "domain", "passwordsettings", "show"])
    if proc.returncode != 0:
        return policy
    policy["raw"] = proc.stdout.strip()
    for line in proc.stdout.splitlines():
        low = line.lower()
        m = re.search(r"(\d+)", line)
        if "minimum password length:" in low and m:
            policy["min_length"] = int(m.group(1))
        elif "password complexity:" in low:
            policy["complexity"] = "off" if "off" in low else "on"
        elif "maximum password age" in low and m:
            policy["max_pwd_age"] = int(m.group(1))
        elif "minimum password age" in low and m:
            policy["min_pwd_age"] = int(m.group(1))
        elif "password history length:" in low and m:
            policy["history_length"] = int(m.group(1))
        elif "account lockout threshold" in low and m:
            policy["lockout_threshold"] = int(m.group(1))

    if policy["complexity"] == "off" and policy["min_length"] <= 6 and policy["max_pwd_age"] == 0 and policy["lockout_threshold"] == 0:
        policy["profile"] = "relaxed"
    elif policy["complexity"] == "on" and policy["min_length"] >= 8:
        policy["profile"] = "strict"
    else:
        policy["profile"] = "custom"
    return policy


def check_password_against_policy(pw: str, policy: dict) -> str | None:
    min_len = max(1, int(policy.get("min_length", 8)))
    if len(pw) < min_len:
        return f"Password too short (minimum {min_len} characters per AD policy)"
    if policy.get("complexity", "on") == "on":
        classes = sum([
            bool(re.search(r"[A-Z]", pw)),
            bool(re.search(r"[a-z]", pw)),
            bool(re.search(r"[0-9]", pw)),
            bool(re.search(r"[^A-Za-z0-9]", pw)),
        ])
        if classes < 3:
            return "Does not meet AD complexity (requires 3 of: upper, lower, digits, symbols)"
    return None


def query_directory_state() -> dict:
    base_dn = get_base_dn()
    domain = base_dn_to_domain(base_dn)
    samba_active = run_cmd(["systemctl", "is-active", "--quiet", "samba-ad-dc"]).returncode == 0
    if not base_dn or not os.path.exists(SAM_LDB):
        return {
            "samba_active": samba_active, "sam_ready": False, "domain": domain, "base_dn": base_dn,
            "password_policy": get_password_policy(), "ous": [], "users": [], "groups": [], "computers": [],
        }

    ous = []
    for r in ldb_search("(objectClass=organizationalUnit)", ["dn", "ou", "description"], base_dn=base_dn):
        dn = (r.get("dn") or [""])[0]
        if not dn:
            continue
        rdn = rel_dn(dn, base_dn)
        parts = [p for p in rdn.split(",") if p]
        name = (r.get("ou") or [extract_cn(dn)])[0]
        ous.append({
            "dn": dn, "rel_dn": rdn, "parent_dn": parent_of_dn(dn), "name": name,
            "description": (r.get("description") or [""])[0],
            "depth": max(0, len(parts) - 1),
            "protected": name.lower() == "domain controllers",
            "object_count": 0,
        })
    ous.sort(key=lambda o: (list(reversed(o["rel_dn"].lower().split(","))), o["name"].lower()))

    computers = []
    for r in ldb_search(
        "(&(objectCategory=computer)(objectClass=computer))",
        ["dn", "cn", "sAMAccountName", "dNSHostName", "operatingSystem", "userAccountControl"],
        base_dn=base_dn,
    ):
        dn = (r.get("dn") or [""])[0]
        if not dn:
            continue
        sam = (r.get("samaccountname") or [""])[0]
        name = (r.get("cn") or [sam.rstrip("$")])[0]
        uac = int((r.get("useraccountcontrol") or ["0"])[0] or "0")
        p_dn = parent_of_dn(dn)
        computers.append({
            "dn": dn, "ou_dn": p_dn, "ou_rel": rel_dn(p_dn, base_dn), "name": name, "sam": sam,
            "dns_host": (r.get("dnshostname") or [""])[0],
            "os": (r.get("operatingsystem") or [""])[0],
            "enabled": not bool(uac & 2),
            "is_dc": "ou=domain controllers" in dn.lower(),
        })
    computers.sort(key=lambda c: c["name"].lower())

    users_with_photo: set[str] = set()
    for pr in ldb_search(
        "(&(objectCategory=person)(objectClass=user)(!(objectClass=computer))(thumbnailPhoto=*))",
        ["sAMAccountName"],
        base_dn=base_dn,
    ):
        psam = (pr.get("samaccountname") or [""])[0].strip().lower()
        if psam:
            users_with_photo.add(psam)

    dn_to_sam: dict[str, str] = {}
    users = []
    for r in ldb_search(
        "(&(objectCategory=person)(objectClass=user)(!(objectClass=computer)))",
        [
            "dn", "sAMAccountName", "givenName", "sn", "displayName", "cn", "mail", "description",
            "userAccountControl", "userWorkstations", "memberOf", "pwdLastSet",
            "uidNumber", "gidNumber", "unixHomeDirectory", "loginShell",
        ],
        base_dn=base_dn,
    ):
        dn = (r.get("dn") or [""])[0]
        sam = (r.get("samaccountname") or [""])[0]
        if not dn or not sam:
            continue
        dn_to_sam[dn.lower()] = sam
        uac = int((r.get("useraccountcontrol") or ["0"])[0] or "0")
        ws_raw = (r.get("userworkstations") or [""])[0]
        try:
            workstations = normalize_workstations(ws_raw)
        except ValueError:
            workstations = [x.strip() for x in ws_raw.split(",") if x.strip()]
        member_of_cns = sorted({extract_cn(gdn) for gdn in r.get("memberof", [])})
        p_dn = parent_of_dn(dn)
        given = (r.get("givenname") or [""])[0]
        sn = (r.get("sn") or [""])[0]
        raw_uid = (r.get("uidnumber") or [""])[0]
        raw_gid = (r.get("gidnumber") or [""])[0]
        users.append({
            "dn": dn, "ou_dn": p_dn, "ou_rel": rel_dn(p_dn, base_dn), "username": sam,
            "given_name": given, "surname": sn,
            "display_name": (r.get("displayname") or r.get("cn") or [sam])[0],
            "mail": (r.get("mail") or [""])[0], "description": (r.get("description") or [""])[0],
            "enabled": not bool(uac & 2), "no_expiry": bool(uac & 65536),
            "pwd_must_change": (r.get("pwdlastset") or [""])[0] == "0",
            "uid_number": int(raw_uid) if raw_uid.isdigit() else None,
            "gid_number": int(raw_gid) if raw_gid.isdigit() else None,
            "unix_home": (r.get("unixhomedirectory") or [""])[0],
            "login_shell": (r.get("loginshell") or [""])[0],
            "workstations": workstations, "groups": member_of_cns,
            "has_photo": sam.lower() in users_with_photo,
            "protected": is_protected_user(sam),
        })
    users.sort(key=lambda u: (u["protected"], u["username"].lower()))

    groups = []
    for r in ldb_search("(objectClass=group)", ["dn", "cn", "sAMAccountName", "description", "member", "gidNumber"], base_dn=base_dn):
        dn = (r.get("dn") or [""])[0]
        name = (r.get("cn") or r.get("samaccountname") or [""])[0]
        if not dn or not name:
            continue
        p_dn = parent_of_dn(dn)
        members = sorted([dn_to_sam.get(mdn.lower(), extract_cn(mdn)) for mdn in r.get("member", [])], key=str.lower)
        low = name.lower()
        raw_ggid = (r.get("gidnumber") or [""])[0]
        groups.append({
            "dn": dn, "ou_dn": p_dn, "ou_rel": rel_dn(p_dn, base_dn), "name": name,
            "description": (r.get("description") or [""])[0],
            "gid_number": int(raw_ggid) if raw_ggid.isdigit() else None,
            "members": members, "member_count": len(members),
            "is_system": low in SYSTEM_GROUP_NAMES or p_dn.lower().startswith("cn=builtin,"),
            "protected": is_protected_group(name),
        })
    groups.sort(key=lambda g: (g["is_system"], g["name"].lower()))

    ou_counts = {o["dn"].lower(): 0 for o in ous}
    for obj in users + groups + computers:
        p = obj["ou_dn"].lower()
        if p in ou_counts:
            ou_counts[p] += 1
    for o in ous:
        p = o["parent_dn"].lower()
        if p in ou_counts:
            ou_counts[p] += 1
    for o in ous:
        o["object_count"] = ou_counts.get(o["dn"].lower(), 0)

    return {
        "samba_active": samba_active, "sam_ready": True, "domain": domain, "base_dn": base_dn,
        "password_policy": get_password_policy(),
        "rfc2307": compute_rfc2307_summary(users, groups),
        "ous": ous, "users": users, "groups": groups, "computers": computers,
    }


def find_user_dn(username: str, base_dn: str) -> tuple[str | None, list[str]]:
    recs = ldb_search(
        f"(&(objectClass=user)(!(objectClass=computer))(sAMAccountName={ldap_escape(username)}))",
        ["dn", "memberOf"], base_dn=base_dn,
    )
    if not recs:
        return None, []
    return (recs[0].get("dn") or [None])[0], recs[0].get("memberof", [])


def clear_dont_expire_passwd(username: str, base_dn: str) -> bool:
    """Clear UF_DONT_EXPIRE_PASSWD (0x10000) so pwdLastSet=0 is enforced by AD KDC.

    Samba's `samba-tool user setpassword --must-change-at-next-login` sets pwdLastSet=0
    but leaves UF_DONT_EXPIRE_PASSWD intact, which causes AD/Kerberos to ignore pwdLastSet=0.
    Unlike `setexpiry --days`, clearing only bit 0x10000 never sets accountExpires.
    """
    recs = ldb_search(
        f"(&(objectClass=user)(!(objectClass=computer))(sAMAccountName={ldap_escape(username)}))",
        ["dn", "userAccountControl"],
        base_dn=base_dn,
    )
    if not recs:
        return False
    dn = (recs[0].get("dn") or [""])[0]
    if not dn:
        return False
    try:
        uac = int((recs[0].get("useraccountcontrol") or ["0"])[0] or "0")
    except ValueError:
        return False
    if uac & UF_DONT_EXPIRE_PASSWD:
        set_ldb_attr(dn, "userAccountControl", str(uac & ~UF_DONT_EXPIRE_PASSWD))
        return True
    return False


def resolve_ou_rel(ou_input: str, base_dn: str, existing_ous: list[dict]) -> str:
    raw = (ou_input or "").strip()
    if not raw or raw.upper() in ("CN=USERS", "DEFAULT"):
        return ""
    if base_dn and raw.lower().endswith("," + base_dn.lower()):
        return rel_dn(raw, base_dn)
    if raw.upper().startswith("OU=") or raw.upper().startswith("CN="):
        return raw
    for o in existing_ous:
        if o["name"].lower() == raw.lower() or o["rel_dn"].lower() == raw.lower():
            return o["rel_dn"]
    if raw.upper() == "USERS":
        return ""
    if "/" in raw:
        parts = [p.strip() for p in raw.split("/") if p.strip()]
        return ",".join(f"OU={p}" for p in reversed(parts))
    return f"OU={raw}"


def ensure_ou_exists(ou_rel: str, base_dn: str) -> None:
    if not ou_rel or ou_rel.upper().startswith("CN="):
        return
    parts = [p.strip() for p in ou_rel.split(",") if p.strip()]
    acc: list[str] = []
    for part in reversed(parts):
        acc.insert(0, part)
        cur_rel = ",".join(acc)
        if not ldb_search("(objectClass=organizationalUnit)", ["dn"], base_dn=f"{cur_rel},{base_dn}", scope="base"):
            run_cmd(["samba-tool", "ou", "create", cur_rel], check=True)


def ensure_group_exists(group_name: str, base_dn: str, default_ou_rel: str = "OU=Groups") -> None:
    if not GROUP_RE.match(group_name):
        raise ValueError(f"Invalid group name: '{group_name}'")
    if ldb_search(f"(&(objectClass=group)(cn={ldap_escape(group_name)}))", ["dn"], base_dn=base_dn):
        return
    cmd = ["samba-tool", "group", "add", group_name]
    if default_ou_rel:
        ensure_ou_exists(default_ou_rel, base_dn)
        cmd.append(f"--groupou={default_ou_rel}")
    run_cmd(cmd, check=True)


def create_single_user(spec: dict, base_dn: str, existing_ous: list[dict], policy: dict, auto_create_missing: bool = False) -> dict:
    username = (spec.get("username") or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError(f"Invalid username: '{username}' (letters, numbers, . _ -; max 20)")
    if is_protected_user(username):
        raise ValueError(f"'{username}' is a reserved system account.")

    password = spec.get("password") or ""
    if spec.get("auto_password") or not password:
        password = generate_ad_password(policy)
    else:
        pw_err = check_password_against_policy(password, policy)
        if pw_err:
            raise ValueError(pw_err)

    given = (spec.get("given_name") or "").strip()
    surname = (spec.get("surname") or "").strip()
    mail = (spec.get("mail") or "").strip()
    description = (spec.get("description") or "").strip()
    ou_rel = resolve_ou_rel(spec.get("ou_dn") or spec.get("ou_rel") or spec.get("ou") or "", base_dn, existing_ous)
    groups = [g.strip() for g in (spec.get("groups") or []) if str(g).strip()]
    workstations = normalize_workstations(spec.get("workstations"))
    must_change = bool(spec.get("must_change", False))
    no_expiry = bool(spec.get("no_expiry", False))

    if ou_rel and auto_create_missing:
        ensure_ou_exists(ou_rel, base_dn)

    cmd = ["samba-tool", "user", "create", username, password]
    if ou_rel and ou_rel.upper().startswith("OU="):
        cmd.append(f"--userou={ou_rel}")
    if given:
        cmd.append(f"--given-name={given}")
    if surname:
        cmd.append(f"--surname={surname}")
    if mail:
        cmd.append(f"--mail-address={mail}")
    if description:
        cmd.append(f"--description={description}")
    if must_change:
        cmd.append("--must-change-at-next-login")

    proc = run_cmd(cmd)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").replace(password, "***").strip()
        raise RuntimeError(err or f"Could not create user {username}")

    if must_change:
        clear_dont_expire_passwd(username, base_dn)
    elif no_expiry:
        run_cmd(["samba-tool", "user", "setexpiry", username, "--noexpiry"])

    dn, _ = find_user_dn(username, base_dn)
    if dn:
        display_name = (spec.get("display_name") or f"{given} {surname}".strip() or username).strip()
        if display_name:
            set_ldb_attr(dn, "displayName", display_name)
        if workstations:
            set_ldb_attr(dn, "userWorkstations", ",".join(workstations))
        uid_num = parse_rfc2307_id(spec.get("uid_number"), "uidNumber")
        gid_num = parse_rfc2307_id(spec.get("gid_number"), "gidNumber")
        unix_home = validate_unix_path(spec.get("unix_home"), "unixHomeDirectory")
        login_shell = validate_unix_path(spec.get("login_shell"), "loginShell")
        if uid_num is not None:
            set_ldb_attr(dn, "uidNumber", str(uid_num))
        if gid_num is not None:
            set_ldb_attr(dn, "gidNumber", str(gid_num))
        if unix_home:
            set_ldb_attr(dn, "unixHomeDirectory", unix_home)
        if login_shell:
            set_ldb_attr(dn, "loginShell", login_shell)
        if spec.get("photo_b64"):
            set_ldb_binary_attr(dn, "thumbnailPhoto", validate_photo_b64(str(spec["photo_b64"])))

    for g in groups:
        if g.lower() == "domain users":
            continue
        if auto_create_missing:
            ensure_group_exists(g, base_dn)
        run_cmd(["samba-tool", "group", "addmembers", g, username])

    return {
        "username": username, "password": password,
        "display_name": f"{given} {surname}".strip() or username,
        "ou_rel": ou_rel or "CN=Users", "groups": groups, "workstations": workstations,
    }


def update_single_user(spec: dict, base_dn: str, existing_ous: list[dict], auto_create_missing: bool = False) -> None:
    username = (spec.get("username") or "").strip()
    if not username:
        raise ValueError("Missing username.")
    dn, current_group_dns = find_user_dn(username, base_dn)
    if not dn:
        raise ValueError(f"User '{username}' not found in AD.")

    for key, attr in (("given_name", "givenName"), ("surname", "sn"), ("mail", "mail"), ("description", "description")):
        if key in spec:
            set_ldb_attr(dn, attr, (spec.get(key) or "").strip())
    if "display_name" in spec:
        set_ldb_attr(dn, "displayName", (spec.get("display_name") or "").strip())
    elif "given_name" in spec or "surname" in spec:
        disp = f"{(spec.get('given_name') or '').strip()} {(spec.get('surname') or '').strip()}".strip()
        if disp:
            set_ldb_attr(dn, "displayName", disp)
    if "workstations" in spec:
        ws = normalize_workstations(spec.get("workstations"))
        set_ldb_attr(dn, "userWorkstations", ",".join(ws) if ws else None)
    if "uid_number" in spec:
        uid_num = parse_rfc2307_id(spec.get("uid_number"), "uidNumber")
        set_ldb_attr(dn, "uidNumber", str(uid_num) if uid_num is not None else None)
    if "gid_number" in spec:
        gid_num = parse_rfc2307_id(spec.get("gid_number"), "gidNumber")
        set_ldb_attr(dn, "gidNumber", str(gid_num) if gid_num is not None else None)
    if "unix_home" in spec:
        uh = validate_unix_path(spec.get("unix_home"), "unixHomeDirectory")
        set_ldb_attr(dn, "unixHomeDirectory", uh or None)
    if "login_shell" in spec:
        ls = validate_unix_path(spec.get("login_shell"), "loginShell")
        set_ldb_attr(dn, "loginShell", ls or None)
    if "photo_b64" in spec:
        raw_photo = spec.get("photo_b64")
        if raw_photo is None or str(raw_photo).strip() == "":
            set_ldb_binary_attr(dn, "thumbnailPhoto", None)
        else:
            set_ldb_binary_attr(dn, "thumbnailPhoto", validate_photo_b64(str(raw_photo)))

    if any(k in spec for k in ("ou_dn", "ou_rel", "ou")):
        target_ou = resolve_ou_rel(spec.get("ou_dn") or spec.get("ou_rel") or spec.get("ou") or "", base_dn, existing_ous)
        cur_parent = rel_dn(parent_of_dn(dn), base_dn)
        target_rel = target_ou or "CN=Users"
        if target_rel.lower() != cur_parent.lower():
            if target_rel.upper().startswith("OU=") and auto_create_missing:
                ensure_ou_exists(target_rel, base_dn)
            run_cmd(["samba-tool", "user", "move", username, target_rel], check=True)

    if "groups" in spec and spec["groups"] is not None:
        desired = {g.strip() for g in spec["groups"] if str(g).strip() and str(g).strip().lower() != "domain users"}
        current = {extract_cn(gdn) for gdn in current_group_dns if extract_cn(gdn).lower() != "domain users"}
        desired_low = {g.lower(): g for g in desired}
        current_low = {g.lower(): g for g in current}
        for gl, gname in desired_low.items():
            if gl not in current_low:
                if auto_create_missing:
                    ensure_group_exists(gname, base_dn)
                run_cmd(["samba-tool", "group", "addmembers", gname, username])
        for gl, gname in current_low.items():
            if gl not in desired_low:
                run_cmd(["samba-tool", "group", "removemembers", gname, username])


def detect_delimiter(sample_lines: list[str]) -> str:
    counts = {"\t": 0, ";": 0, ",": 0}
    for ln in sample_lines[:10]:
        for d in counts:
            counts[d] += ln.count(d)
    best = max(counts.items(), key=lambda kv: kv[1])
    return best[0] if best[1] > 0 else ","


def parse_bulk_rows(payload: dict, state: dict) -> list[dict]:
    raw_text = (payload.get("csv_text") or "").lstrip("\ufeff").strip()
    if not raw_text:
        return []
    lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        return []
    delim = detect_delimiter(lines)
    raw_rows = [row for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=delim) if any(c.strip() for c in row)]
    if not raw_rows:
        return []

    first_norm = [strip_accents(c).strip().lower().replace(" ", "_") for c in raw_rows[0]]
    mapped_header = [HEADER_MAP.get(c) for c in first_norm]
    if any(mapped_header):
        col_keys = mapped_header
        data_rows = raw_rows[1:]
    else:
        col_keys = ["username", "given_name", "surname", "password", "groups", "workstations", "ou"]
        data_rows = raw_rows

    existing_users_map = {u["username"].lower(): u for u in state["users"]}
    existing_ous = state["ous"]
    policy = state["password_policy"]
    default_ou = (payload.get("default_ou") or "").strip()
    default_groups = [g.strip() for g in (payload.get("default_groups") or []) if str(g).strip()]
    password_mode = payload.get("password_mode") or "csv_or_common"
    common_password = payload.get("common_password") or ""
    existing_mode = payload.get("existing_mode") or "skip"
    planned_usernames = set(existing_users_map.keys())
    parsed = []

    for idx, row in enumerate(data_rows, start=1):
        rec: dict = {}
        for col_i, key in enumerate(col_keys):
            if not key or col_i >= len(row):
                continue
            val = row[col_i].strip()
            if key == "groups":
                prev = rec.get("groups", [])
                if val:
                    prev.extend([g.strip() for g in re.split(r"[|,]+", val) if g.strip()])
                rec["groups"] = prev
            else:
                rec[key] = val

        if rec.get("full_name") and not rec.get("given_name"):
            parts = rec["full_name"].split()
            rec["given_name"] = parts[0]
            if len(parts) >= 2:
                rec["surname"] = " ".join(parts[1:])

        given = rec.get("given_name", "").strip()
        surname = rec.get("surname", "").strip()
        username = rec.get("username", "").strip()
        auto_user = False
        if not username and (given or surname):
            auto_user = True
            g_tok = slugify_token(given.split()[0] if given else "")
            s_tok = slugify_token(surname.split()[0] if surname else "")
            base_u = (f"{g_tok[:1]}.{s_tok}" if (g_tok and s_tok) else (g_tok or s_tok))[:18] or f"user{idx}"
            cand, n = base_u, 2
            while cand.lower() in planned_usernames:
                cand = f"{base_u[:17]}{n}"
                n += 1
            username = cand

        row_groups = list(default_groups)
        for g in rec.get("groups", []):
            if g and g.lower() not in {x.lower() for x in row_groups}:
                row_groups.append(g)

        ou_val = rec.get("ou") or default_ou
        ou_rel = resolve_ou_rel(ou_val, state["base_dn"], existing_ous) if ou_val else ""

        errors = []
        ws_list = []
        if rec.get("workstations"):
            try:
                ws_list = normalize_workstations(rec["workstations"])
            except ValueError as exc:
                errors.append(str(exc))

        if not username:
            errors.append("Missing username")
        elif not USERNAME_RE.match(username):
            errors.append(f"Invalid username: '{username}'")
        elif is_protected_user(username):
            errors.append(f"'{username}' is a reserved system account")

        row_pw = rec.get("password", "").strip()
        pw_source = "csv"
        if password_mode == "random":
            row_pw, pw_source = "", "auto"
        elif password_mode == "common":
            row_pw, pw_source = common_password, "common"
        elif not row_pw:
            if common_password:
                row_pw, pw_source = common_password, "common"
            else:
                pw_source = "auto"

        if username.lower() in existing_users_map:
            action = "update" if existing_mode == "update" else "skip"
        else:
            action = "create"
            if row_pw:
                pw_err = check_password_against_policy(row_pw, policy)
                if pw_err:
                    errors.append(pw_err)
            if username:
                if username.lower() in planned_usernames and not auto_user:
                    errors.append(f"Duplicate username in batch: '{username}'")
                planned_usernames.add(username.lower())

        parsed.append({
            "row": idx, "status": "error" if errors else action, "errors": errors,
            "username": username, "given_name": given, "surname": surname,
            "display_name": f"{given} {surname}".strip() or username,
            "password": row_pw, "pw_source": pw_source, "ou_rel": ou_rel or "CN=Users",
            "groups": row_groups, "workstations": ws_list,
            "mail": rec.get("mail", ""), "description": rec.get("description", ""),
        })
    return parsed


def remove_inventory_files(computer_name: str, inventory_dir: str | Path = INVENTORY_DIR) -> list[str]:
    """Delete stale inventory JSON file(s) matching computer_name case-insensitively (one-way cascade)."""
    target_low = (computer_name or "").strip().rstrip("$").lower()
    if not target_low:
        return []
    inv_path = Path(inventory_dir)
    if not inv_path.is_dir():
        return []
    removed: list[str] = []
    for entry in sorted(inv_path.iterdir()):
        if not entry.is_file() or entry.suffix.lower() != ".json":
            continue
        if entry.stem.lower() == target_low:
            try:
                entry.unlink()
                removed.append(entry.name)
            except OSError:
                continue
    return removed


def main() -> None:
    if len(sys.argv) < 2:
        fail("Usage: backend.py <action>")
    action = sys.argv[1].strip().lower()

    if action == "state":
        ok(query_directory_state())

    payload = read_payload()

    if action == "get-user-photo":
        if not os.path.exists(SAM_LDB):
            fail("Samba AD DC is not initialized (/var/lib/samba/private/sam.ldb not found).")
        username = (payload.get("username") or "").strip()
        if not username:
            fail("Missing username.")
        b64, mime = get_user_photo_b64(username, get_base_dn())
        ok({"username": username, "has_photo": bool(b64), "photo_b64": b64 or "", "mime": mime})

    state = query_directory_state()
    if not state.get("sam_ready"):
        fail("Samba AD DC is not initialized (/var/lib/samba/private/sam.ldb not found).")
    base_dn = state["base_dn"]

    try:
        if action == "set-user-photo":
            username = (payload.get("username") or "").strip()
            if not username:
                fail("Missing username.")
            dn, _ = find_user_dn(username, base_dn)
            if not dn:
                fail(f"User '{username}' not found in AD.")
            raw_photo = payload.get("photo_b64")
            if raw_photo is None or str(raw_photo).strip() == "":
                set_ldb_binary_attr(dn, "thumbnailPhoto", None)
                audit_record("clear_user_photo", username, True)
                ok({"username": username, "has_photo": False, "message": f"Profile photo removed for '{username}'."})
            else:
                blob = validate_photo_b64(str(raw_photo))
                set_ldb_binary_attr(dn, "thumbnailPhoto", blob)
                audit_record("set_user_photo", username, True, {"bytes": len(blob)})
                ok({"username": username, "has_photo": True, "bytes": len(blob), "message": f"Profile photo saved for '{username}'."})

        elif action == "create-user":
            res = create_single_user(payload, base_dn, state["ous"], state["password_policy"], bool(payload.get("auto_create_missing", True)))
            audit_record("create_user", res["username"], True, {"ou_rel": res["ou_rel"]})
            ok({"user": res, "message": f"User '{res['username']}' created."})

        elif action == "update-user":
            update_single_user(payload, base_dn, state["ous"], bool(payload.get("auto_create_missing", True)))
            audit_record("update_user", str(payload.get("username") or ""), True)
            ok({"message": f"User '{payload.get('username')}' updated."})

        elif action == "reset-password":
            username = (payload.get("username") or "").strip()
            if not username:
                fail("Missing username.")
            pw = payload.get("password") or ""
            if payload.get("auto_password") or not pw:
                pw = generate_ad_password(state["password_policy"])
            else:
                pw_err = check_password_against_policy(pw, state["password_policy"])
                if pw_err:
                    fail(pw_err)
            cmd = ["samba-tool", "user", "setpassword", username, f"--newpassword={pw}"]
            if payload.get("must_change"):
                cmd.append("--must-change-at-next-login")
            proc = run_cmd(cmd)
            if proc.returncode != 0:
                fail(f"Password reset failed: {(proc.stderr or proc.stdout or '').replace(pw, '***').strip()}")
            if payload.get("must_change"):
                clear_dont_expire_passwd(username, base_dn)
            elif payload.get("no_expiry"):
                run_cmd(["samba-tool", "user", "setexpiry", username, "--noexpiry"])
            audit_record("reset_password", username, True)
            ok({"username": username, "password": pw, "message": f"Password updated for '{username}'."})

        elif action == "set-enabled":
            username = (payload.get("username") or "").strip()
            enabled = bool(payload.get("enabled", True))
            if is_protected_user(username):
                fail(f"Protected account '{username}' cannot be disabled.")
            run_cmd(["samba-tool", "user", "enable" if enabled else "disable", username], check=True)
            audit_record("set_enabled", username, True, {"enabled": enabled})
            ok({"message": f"User '{username}' {'enabled' if enabled else 'disabled'}."})

        elif action == "delete-user":
            username = (payload.get("username") or "").strip()
            if is_protected_user(username):
                fail(f"Protected account '{username}' cannot be deleted.")
            run_cmd(["samba-tool", "user", "delete", username], check=True)
            audit_record("delete_user", username, True)
            ok({"message": f"User '{username}' deleted."})

        elif action == "preview-bulk":
            rows = parse_bulk_rows(payload, state)
            summary = {k: sum(1 for r in rows if r["status"] == k) for k in ("create", "update", "skip", "error")}
            summary["total"] = len(rows)
            ok({"rows": [{k: v for k, v in r.items() if k != "password"} for r in rows], "summary": summary})

        elif action == "bulk-users":
            rows = parse_bulk_rows(payload, state)
            auto_create = bool(payload.get("auto_create_missing", True))
            no_expiry = bool(payload.get("no_expiry", True))
            must_change = bool(payload.get("must_change", False))
            created, updated, skipped, failed = [], [], [], []
            for r in rows:
                if r["status"] == "error":
                    failed.append({"row": r["row"], "username": r["username"], "error": "; ".join(r["errors"])})
                    continue
                if r["status"] == "skip":
                    skipped.append({"row": r["row"], "username": r["username"]})
                    continue
                try:
                    if r["status"] == "create":
                        res = create_single_user(
                            {**r, "auto_password": not bool(r["password"]), "no_expiry": no_expiry, "must_change": must_change},
                            base_dn, state["ous"], state["password_policy"], auto_create,
                        )
                        created.append(res)
                    elif r["status"] == "update":
                        upd = {"username": r["username"]}
                        if r["given_name"]:
                            upd["given_name"] = r["given_name"]
                        if r["surname"]:
                            upd["surname"] = r["surname"]
                        if r["ou_rel"] and r["ou_rel"] != "CN=Users":
                            upd["ou_rel"] = r["ou_rel"]
                        if r["workstations"]:
                            upd["workstations"] = r["workstations"]
                        update_single_user(upd, base_dn, state["ous"], auto_create)
                        for g in r["groups"]:
                            if g.lower() != "domain users":
                                if auto_create:
                                    ensure_group_exists(g, base_dn)
                                run_cmd(["samba-tool", "group", "addmembers", g, r["username"]])
                        updated.append({"username": r["username"], "ou_rel": r["ou_rel"]})
                except Exception as exc:
                    failed.append({"row": r["row"], "username": r["username"], "error": str(exc)})
            audit_record("bulk_users", "batch", True, {"created": len(created), "updated": len(updated), "failed": len(failed)})
            ok({
                "created": created, "updated": updated, "skipped": skipped, "failed": failed,
                "message": f"Batch finished: {len(created)} created, {len(updated)} updated, {len(skipped)} skipped, {len(failed)} errors.",
            })

        elif action == "batch-action":
            op = (payload.get("op") or "").strip().lower()
            usernames = [str(u).strip() for u in (payload.get("usernames") or []) if str(u).strip()]
            if not usernames:
                fail("Select at least one user.")
            done_list, err_list, creds = [], [], []
            for uname in usernames:
                try:
                    if op in ("disable", "delete") and is_protected_user(uname):
                        raise ValueError("Protected system account")
                    if op == "enable":
                        run_cmd(["samba-tool", "user", "enable", uname], check=True)
                    elif op == "disable":
                        run_cmd(["samba-tool", "user", "disable", uname], check=True)
                    elif op == "delete":
                        run_cmd(["samba-tool", "user", "delete", uname], check=True)
                    elif op == "move_ou":
                        target = resolve_ou_rel(payload.get("ou_rel") or "", base_dn, state["ous"]) or "CN=Users"
                        run_cmd(["samba-tool", "user", "move", uname, target], check=True)
                    elif op == "add_group":
                        run_cmd(["samba-tool", "group", "addmembers", str(payload.get("group") or "").strip(), uname], check=True)
                    elif op == "remove_group":
                        run_cmd(["samba-tool", "group", "removemembers", str(payload.get("group") or "").strip(), uname], check=True)
                    elif op == "set_workstations":
                        ws = normalize_workstations(payload.get("workstations"))
                        dn, _ = find_user_dn(uname, base_dn)
                        if not dn:
                            raise ValueError("User not found")
                        set_ldb_attr(dn, "userWorkstations", ",".join(ws) if ws else None)
                    elif op == "reset_password":
                        pw = payload.get("password") or ""
                        if payload.get("auto_password") or not pw:
                            pw = generate_ad_password(state["password_policy"])
                        else:
                            pw_err = check_password_against_policy(pw, state["password_policy"])
                            if pw_err:
                                raise ValueError(pw_err)
                        cmd = ["samba-tool", "user", "setpassword", uname, f"--newpassword={pw}"]
                        if payload.get("must_change"):
                            cmd.append("--must-change-at-next-login")
                        proc = run_cmd(cmd)
                        if proc.returncode != 0:
                            raise RuntimeError((proc.stderr or proc.stdout or "").replace(pw, "***").strip())
                        if payload.get("must_change"):
                            clear_dont_expire_passwd(uname, base_dn)
                        creds.append({"username": uname, "password": pw})
                    else:
                        raise ValueError(f"Unknown batch op: {op}")
                    done_list.append(uname)
                except Exception as exc:
                    err_list.append({"username": uname, "error": str(exc)})
            audit_record(f"batch_{op}", ",".join(done_list[:10]), True, {"done": len(done_list), "errors": len(err_list)})
            ok({"done": done_list, "errors": err_list, "credentials": creds, "message": f"Action '{op}': {len(done_list)} done, {len(err_list)} errors."})

        elif action == "create-group":
            name = (payload.get("name") or "").strip()
            if not GROUP_RE.match(name):
                fail("Invalid group name.")
            ou_rel = resolve_ou_rel(payload.get("ou_rel") or "OU=Groups", base_dn, state["ous"])
            cmd = ["samba-tool", "group", "add", name]
            if ou_rel and ou_rel.upper().startswith("OU="):
                ensure_ou_exists(ou_rel, base_dn)
                cmd.append(f"--groupou={ou_rel}")
            if payload.get("description"):
                cmd.append(f"--description={str(payload['description']).strip()}")
            gid_num = parse_rfc2307_id(payload.get("gid_number"), "gidNumber")
            if payload.get("auto_rfc2307") and gid_num is None:
                gid_num = state["rfc2307"]["next_gid"]
            if gid_num is not None:
                cmd.append(f"--nis-domain={get_nis_domain(base_dn)}")
                cmd.append(f"--gid-number={gid_num}")
            run_cmd(cmd, check=True)
            audit_record("create_group", name, True, {"ou_rel": ou_rel, "gid_number": gid_num})
            ok({"message": f"Group '{name}' created.", "gid_number": gid_num})

        elif action == "set-group-gid":
            name = (payload.get("name") or "").strip()
            if not name:
                fail("Missing group name.")
            gid_num = parse_rfc2307_id(payload.get("gid_number"), "gidNumber")
            recs = ldb_search(f"(&(objectClass=group)(cn={ldap_escape(name)}))", ["dn"], base_dn=base_dn)
            if not recs:
                fail(f"Group '{name}' not found.")
            gdn = (recs[0].get("dn") or [""])[0]
            set_ldb_attr(gdn, "gidNumber", str(gid_num) if gid_num is not None else None)
            audit_record("set_group_gid", name, True, {"gid_number": gid_num})
            ok({"message": f"Updated UNIX GID on '{name}'.", "gid_number": gid_num})

        elif action == "delete-group":
            name = (payload.get("name") or "").strip()
            if is_protected_group(name):
                fail(f"Protected group '{name}' cannot be deleted.")
            run_cmd(["samba-tool", "group", "delete", name], check=True)
            audit_record("delete_group", name, True)
            ok({"message": f"Group '{name}' deleted."})

        elif action == "group-members":
            name = (payload.get("name") or "").strip()
            op = (payload.get("op") or "add").strip().lower()
            members = [str(m).strip() for m in (payload.get("members") or []) if str(m).strip()]
            if not name or not members:
                fail("Specify group and at least one member.")
            run_cmd(["samba-tool", "group", "addmembers" if op == "add" else "removemembers", name, ",".join(members)], check=True)
            audit_record("group_members", name, True, {"op": op, "count": len(members)})
            ok({"message": f"Updated members on '{name}' ({len(members)})."})

        elif action == "create-ou":
            name = (payload.get("name") or "").strip()
            if not OU_NAME_RE.match(name):
                fail("Invalid OU name.")
            parent_rel = resolve_ou_rel(payload.get("parent_rel") or "", base_dn, state["ous"])
            ou_rel = f"OU={name},{parent_rel}" if parent_rel else f"OU={name}"
            cmd = ["samba-tool", "ou", "create", ou_rel]
            if payload.get("description"):
                cmd.append(f"--description={str(payload['description']).strip()}")
            run_cmd(cmd, check=True)
            audit_record("create_ou", ou_rel, True)
            ok({"ou_rel": ou_rel, "message": f"OU '{ou_rel}' created."})

        elif action == "delete-ou":
            ou_rel = resolve_ou_rel(payload.get("ou_rel") or "", base_dn, state["ous"])
            if not ou_rel or ou_rel.lower() == "ou=domain controllers":
                fail("This OU cannot be deleted.")
            force = bool(payload.get("force", False))
            if force:
                full_ou = f"{ou_rel},{base_dn}".lower()
                for u in state["users"]:
                    if u["protected"] and u["dn"].lower().endswith(full_ou):
                        fail(f"Cannot force delete: protected account '{u['username']}' is inside {ou_rel}.")
            cmd = ["samba-tool", "ou", "delete", ou_rel]
            if force:
                cmd.append("--force-subtree-delete")
            run_cmd(cmd, check=True)
            audit_record("delete_ou", ou_rel, True, {"force": force})
            ok({"message": f"OU '{ou_rel}' deleted."})

        elif action == "move-computer":
            name = (payload.get("name") or "").strip().rstrip("$")
            target = resolve_ou_rel(payload.get("ou_rel") or "", base_dn, state["ous"]) or "CN=Computers"
            if not name:
                fail("Missing computer name.")
            run_cmd(["samba-tool", "computer", "move", name, target], check=True)
            audit_record("move_computer", name, True, {"ou_rel": target})
            ok({"message": f"Computer '{name}' moved to {target}."})

        elif action == "set-computer-enabled":
            name = (payload.get("name") or "").strip().rstrip("$")
            enabled = bool(payload.get("enabled", True))
            if not name or not re.match(r"^[A-Za-z0-9._-]{1,64}$", name):
                fail("Invalid computer name.")
            if any(c["name"].lower() == name.lower() and c.get("is_dc") for c in state["computers"]):
                fail("Domain Controllers cannot be disabled.")
            sam = f"{name}$"
            run_cmd(["samba-tool", "user", "enable" if enabled else "disable", sam], check=True)
            audit_record("set_computer_enabled", name, True, {"enabled": enabled})
            ok({"message": f"Computer '{name}' {'enabled' if enabled else 'disabled'}."})

        elif action == "delete-computer":
            name = (payload.get("name") or "").strip().rstrip("$")
            if not name:
                fail("Missing computer name.")
            target_low = name.lower()
            cleaned_users: list[str] = []
            for u in state["users"]:
                ws_list = u.get("workstations") or []
                if any(str(w).strip().lower() == target_low for w in ws_list):
                    remaining = [w for w in ws_list if str(w).strip().lower() != target_low]
                    u_dn, _ = find_user_dn(u["username"], base_dn)
                    if u_dn:
                        set_ldb_attr(u_dn, "userWorkstations", ",".join(remaining) if remaining else None)
                        cleaned_users.append(u["username"])
            run_cmd(["samba-tool", "computer", "delete", name], check=True)
            removed_inv = remove_inventory_files(name)
            audit_meta: dict = {}
            if cleaned_users:
                audit_meta["cleaned_users"] = cleaned_users
            if removed_inv:
                audit_meta["removed_inventory"] = removed_inv
            audit_record("delete_computer", name, True, audit_meta or None)
            msg = f"Computer '{name}' deleted from domain."
            if cleaned_users:
                msg += f" Removed from userWorkstations of {len(cleaned_users)} user(s)."
            if removed_inv:
                msg += f" Cleaned {len(removed_inv)} stale inventory file(s)."
            ok({"message": msg, "cleaned_users": cleaned_users, "removed_inventory": removed_inv})

        elif action == "set-password-policy":
            cmd = ["samba-tool", "domain", "passwordsettings", "set"]
            preset = (payload.get("preset") or "").strip().lower()
            if preset == "relaxed":
                cmd += ["--complexity=off", "--min-pwd-length=6", "--min-pwd-age=0", "--max-pwd-age=0", "--history-length=0", "--account-lockout-threshold=0"]
            elif preset == "strict":
                cmd += ["--complexity=on", "--min-pwd-length=8", "--min-pwd-age=1", "--max-pwd-age=90", "--history-length=12", "--account-lockout-threshold=5"]
            else:
                if "min_length" in payload:
                    cmd.append(f"--min-pwd-length={max(1, min(int(payload['min_length']), 24))}")
                if "complexity" in payload:
                    cx = "on" if str(payload["complexity"]).lower() in ("on", "true", "1") else "off"
                    cmd.append(f"--complexity={cx}")
                if "max_pwd_age" in payload:
                    cmd.append(f"--max-pwd-age={max(0, min(int(payload['max_pwd_age']), 999))}")
                if "min_pwd_age" in payload:
                    cmd.append(f"--min-pwd-age={max(0, min(int(payload['min_pwd_age']), 99))}")
                if "history_length" in payload:
                    cmd.append(f"--history-length={max(0, min(int(payload['history_length']), 24))}")
                if "lockout_threshold" in payload:
                    cmd.append(f"--account-lockout-threshold={max(0, min(int(payload['lockout_threshold']), 999))}")
            if len(cmd) <= 4:
                fail("No password policy parameters specified.")
            run_cmd(cmd, check=True)
            audit_record("set_password_policy", preset or "custom", True)
            ok({"password_policy": get_password_policy(), "message": "Domain password policy updated."})

        else:
            fail(f"Unknown action: {action}")
    except Exception as exc:
        audit_record(action, "", False, {"error": str(exc)})
        fail(str(exc))


if __name__ == "__main__":
    main()
