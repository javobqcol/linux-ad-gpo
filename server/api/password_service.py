# SPDX-License-Identifier: GPL-3.0-or-later
"""DM-agnostic Active Directory self-service password expiry preflight and change.

Provides two neutral domain operations over the Core HTTPS API (:8760):
  1. preflight(username, password, peer_ip):
     Checks whether an AD user has an expired password (pwdLastSet=0 or maxPwdAge
     exceeded, without UF_DONT_EXPIRE_PASSWD) AND the supplied current password is
     valid via Kerberos `kinit -S kadmin/changepw`. Returns 'continue' on every
     negative case (unknown user, local user, non-expired user, wrong password) to
     prevent user enumeration.
  2. change_password(username, current_password, new_password, peer_ip):
     Authenticates strictly as the user with `current_password` against Samba AD
     (via `samba.net.Net.change_password` with `samba-tool user password` fallback)
     so AD itself enforces domain complexity, minimum length, and password history
     and clears pwdLastSet=0 atomically.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from typing import Any, Callable

from .ad_directory import ADDirectory, ldap_escape, parse_ldif

UF_ACCOUNTDISABLE = 0x0002
UF_DONT_EXPIRE_PASSWD = 0x10000
WINDOWS_EPOCH_OFFSET_SEC = 11644473600
USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
PROTECTED_USERS = frozenset({"administrator", "guest", "krbtgt"})


class SlidingWindowRateLimiter:
    """Thread-safe per-key sliding-window rate limiter with bounded key growth."""

    def __init__(self, max_requests: int = 15, window_seconds: float = 60.0, max_keys: int = 2048) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1.0, float(window_seconds))
        self.max_keys = max(16, int(max_keys))
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - self.window_seconds
        with self._lock:
            if key not in self._hits and len(self._hits) >= self.max_keys:
                stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
                for k in stale:
                    self._hits.pop(k, None)
                if len(self._hits) >= self.max_keys:
                    oldest_key = next(iter(self._hits))
                    self._hits.pop(oldest_key, None)
            dq = self._hits.setdefault(key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                return False
            dq.append(ts)
            return True


def normalize_username(raw: str) -> str:
    """Normalize DOMAIN\\user or user@realm into bare sAMAccountName."""
    s = str(raw or "").strip()
    if "\\" in s:
        s = s.rsplit("\\", 1)[-1]
    if "@" in s:
        s = s.split("@", 1)[0]
    return s.strip()


def is_eligible_username(username: str) -> bool:
    low = username.lower()
    if not username or not USERNAME_RE.match(username):
        return False
    if low in PROTECTED_USERS or low.startswith("dns-") or low.endswith("$"):
        return False
    return True


def filetime_to_unix(filetime_val: int) -> float:
    """Convert a positive Windows FILETIME (100ns ticks since 1601) to Unix seconds."""
    return (filetime_val / 10_000_000.0) - WINDOWS_EPOCH_OFFSET_SEC


def is_password_expired(
    *,
    uac: int,
    pwd_last_set: int,
    max_pwd_age_days: int = 0,
    now_unix: float | None = None,
) -> bool:
    """Evaluate AD password expiry rules (MS-ADTS)."""
    if uac & UF_ACCOUNTDISABLE:
        return False
    if uac & UF_DONT_EXPIRE_PASSWD:
        return False
    if pwd_last_set == 0:
        return True
    if max_pwd_age_days > 0 and pwd_last_set > 0:
        now_ts = time.time() if now_unix is None else float(now_unix)
        set_ts = filetime_to_unix(pwd_last_set)
        return (now_ts - set_ts) >= (max_pwd_age_days * 86400.0)
    return False


def parse_password_policy_output(text: str) -> dict[str, Any]:
    """Parse `samba-tool domain passwordsettings show` output."""
    policy: dict[str, Any] = {
        "min_length": 8,
        "complexity": "on",
        "max_pwd_age": 0,
    }
    for line in (text or "").splitlines():
        low = line.lower()
        m = re.search(r"(\d+)", line)
        if "minimum password length:" in low and m:
            policy["min_length"] = int(m.group(1))
        elif "password complexity:" in low:
            policy["complexity"] = "off" if "off" in low else "on"
        elif "maximum password age" in low and m:
            policy["max_pwd_age"] = int(m.group(1))
    return policy


def friendly_change_error(raw_error: str) -> tuple[str, int]:
    """Map Samba/Kerberos password-change errors to safe user-facing messages and HTTP status."""
    msg = str(raw_error or "").strip()
    low = msg.lower()
    if any(tok in low for tok in ("logon_failure", "wrong_password", "invalid credentials", "preauthentication failed", "decrypt integrity")):
        return "Current password is incorrect.", 401
    if any(tok in low for tok in ("password_restriction", "complexity", "history", "minimum", "too short", "constraint", "quality")):
        return "New password does not meet the domain password policy (length, complexity, or history).", 400
    if any(tok in low for tok in ("account_disabled", "account_locked", "account_expired")):
        return "Account is disabled, locked, or expired.", 403
    return "Could not update password. Please verify your credentials and domain password policy.", 400


class PasswordService:
    """Self-service AD password expiry preflight and user-authenticated password change."""

    def __init__(
        self,
        directory: ADDirectory,
        *,
        domain: str = "",
        rate_limiter: SlidingWindowRateLimiter | None = None,
        policy_loader: Callable[[], dict[str, Any]] | None = None,
        credential_verifier: Callable[[str, str], bool] | None = None,
        password_changer: Callable[[str, str, str], tuple[bool, str]] | None = None,
    ) -> None:
        self.directory = directory
        self.domain = (domain or directory.domain or "").strip().lower()
        self.realm = self.domain.upper()
        self.rate_limiter = rate_limiter or SlidingWindowRateLimiter()
        self._policy_loader = policy_loader or self._load_domain_policy
        self._credential_verifier = credential_verifier or self._verify_kadmin_changepw
        self._password_changer = password_changer or self._change_via_samba

    def _query_user_expiry_attrs(self, username: str) -> tuple[int, int] | None:
        """Fresh sam.ldb lookup for userAccountControl and pwdLastSet (uncached)."""
        base_dn = self.directory.get_base_dn()
        u_esc = ldap_escape(username)
        recs = self.directory._search(
            f"(&(objectClass=user)(!(objectClass=computer))(sAMAccountName={u_esc}))",
            ["userAccountControl", "pwdLastSet"],
            base_dn=base_dn or None,
        )
        if not recs:
            return None
        rec = recs[0]
        try:
            uac = int((rec.get("useraccountcontrol") or ["0"])[0] or "0")
            pls = int((rec.get("pwdlastset") or ["-1"])[0] or "-1")
        except ValueError:
            return None
        return uac, pls

    def _load_domain_policy(self) -> dict[str, Any]:
        try:
            proc = subprocess.run(
                ["samba-tool", "domain", "passwordsettings", "show"],
                text=True,
                capture_output=True,
                timeout=5,
                check=False,
                env={**os.environ, "LC_ALL": "C.UTF-8"},
            )
            if proc.returncode == 0:
                return parse_password_policy_output(proc.stdout)
        except Exception:
            pass
        return {"min_length": 8, "complexity": "on", "max_pwd_age": 0}

    def _verify_kadmin_changepw(self, username: str, current_password: str) -> bool:
        """Verify user's current password via Kerberos kadmin/changepw (works when pwdLastSet=0)."""
        if not self.realm or not current_password:
            return False
        cc_fd, cc_path = tempfile.mkstemp(prefix="gpo_kcc_")
        os.close(cc_fd)
        try:
            os.chmod(cc_path, 0o600)
            principal = f"{username}@{self.realm}"
            proc = subprocess.run(
                ["kinit", "-S", "kadmin/changepw", "-c", f"FILE:{cc_path}", principal],
                input=current_password + "\n",
                text=True,
                capture_output=True,
                timeout=8,
                check=False,
                env={**os.environ, "LC_ALL": "C.UTF-8"},
            )
            return proc.returncode == 0
        except Exception:
            return False
        finally:
            try:
                os.unlink(cc_path)
            except OSError:
                pass

    def _change_via_samba(self, username: str, current_password: str, new_password: str) -> tuple[bool, str]:
        """Change password strictly as the authenticating user via Samba Python bindings."""
        try:
            from samba.credentials import Credentials  # type: ignore[import-not-found]
            from samba.net import Net  # type: ignore[import-not-found]
            from samba.param import LoadParm  # type: ignore[import-not-found]

            lp = LoadParm()
            lp.load_default()
            creds = Credentials()
            creds.guess(lp)
            creds.set_username(username)
            creds.set_password(current_password)
            net = Net(creds, lp, server="127.0.0.1")
            net.change_password(new_password)
            return True, ""
        except ImportError:
            return False, "Samba Python bindings are not available on this host."
        except Exception as exc:
            return False, str(exc)

    def preflight(self, *, username: str, password: str, peer_ip: str) -> tuple[dict[str, Any], int]:
        if not self.rate_limiter.allow(peer_ip):
            return {"ok": False, "error": "rate_limited"}, 429

        clean_user = normalize_username(username)
        if not is_eligible_username(clean_user) or not password or len(password) > 256 or "\x00" in password:
            return {"ok": True, "status": "continue"}, 200

        attrs = self._query_user_expiry_attrs(clean_user)
        if attrs is None:
            return {"ok": True, "status": "continue"}, 200

        uac, pwd_last_set = attrs
        policy = self._policy_loader()
        if not is_password_expired(uac=uac, pwd_last_set=pwd_last_set, max_pwd_age_days=int(policy.get("max_pwd_age", 0) or 0)):
            return {"ok": True, "status": "continue"}, 200

        if not self._credential_verifier(clean_user, password):
            return {"ok": True, "status": "continue"}, 200

        return {
            "ok": True,
            "status": "password_change_required",
            "policy": {
                "min_length": int(policy.get("min_length", 8) or 8),
                "complexity": str(policy.get("complexity", "on")),
            },
        }, 200

    def change_password(
        self,
        *,
        username: str,
        current_password: str,
        new_password: str,
        peer_ip: str,
    ) -> tuple[dict[str, Any], int]:
        if not self.rate_limiter.allow(peer_ip):
            return {"ok": False, "error": "rate_limited"}, 429

        clean_user = normalize_username(username)
        if not is_eligible_username(clean_user):
            return {"ok": False, "error": "Invalid username."}, 400
        if not current_password or not new_password:
            return {"ok": False, "error": "Current and new passwords are required."}, 400
        if len(current_password) > 256 or len(new_password) > 256 or "\x00" in current_password or "\x00" in new_password:
            return {"ok": False, "error": "Invalid password payload."}, 400
        if new_password == current_password:
            return {"ok": False, "error": "New password must be different from the current password."}, 400

        ok_flag, raw_err = self._password_changer(clean_user, current_password, new_password)
        if not ok_flag:
            msg, code = friendly_change_error(raw_err)
            return {"ok": False, "error": msg}, code

        return {"ok": True, "username": clean_user}, 200
