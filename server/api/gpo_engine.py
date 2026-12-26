# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic, AD-neutral GPO precedence engine for linux-ad-gpo.

Strict evaluation order (later rules override earlier rules):
  1. scope = "machine":
       Root OU -> ... -> Leaf OU -> Computer Group -> Computer
  2. scope = "user":
       Root OU -> ... -> Leaf OU -> User Group -> User
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .ad_directory import ADPrincipal

FLATPAK_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$")
SUDO_GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")
PRINTER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
PRINTER_URI_RE = re.compile(r"^(ipps?|socket|lpd)://[A-Za-z0-9._:@%/-]{3,240}$")
REDIRECTABLE_XDG_FOLDERS: tuple[str, ...] = ("DESKTOP", "DOCUMENTS", "DOWNLOAD", "PICTURES", "MUSIC", "VIDEOS")
SHARE_FOLDER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")

# Allowed SDDM greeter layout presets (shipped by client/lib/01-base-sddm.sh).
SDDM_THEME_STYLES: frozenset[str] = frozenset({"dark", "light", "split"})

# Portable wallpaper image scaling / fit modes (R-10: login screen, desktop, lockscreen).
# Restricted to the 4 modes officially supported by KDE Plasma 6.6+ org.kde.image, SDDM, and GDM.
WALLPAPER_FIT_MODES: frozenset[str] = frozenset({"fill", "fit", "center", "stretch"})
WALLPAPER_FIT_RULES: frozenset[str] = frozenset({
    "sddm_login_wallpaper_fit",
    "desktop_wallpaper_fit",
    "lockscreen_wallpaper_fit",
})

# Allowed NFSv4 security flavors (Kerberized sec=krb5 recommended for AD fleets; sys for legacy/NAS exports).
NFS_SEC_MODES: frozenset[str] = frozenset({"krb5", "krb5i", "krb5p", "sys"})

# Rules that only make sense machine-wide (login screen / boot / privileged sudo). Ignored in user-scope
# policies so greeter or sudoers configuration never depends on who is logged in.
MACHINE_ONLY_RULES: frozenset[str] = frozenset({
    "sddm_theme_style",
    "sddm_login_wallpaper_fit",
    "sudo_groups_enabled",
    "sudo_groups",
    "printers_enabled",
    "printers",
})

# Dependent fields that are only merged when their controlling toggle is truthy in the SAME policy.
DEPENDENT_GUARDS: dict[str, str] = {
    "desktop_wallpaper_path": "desktop_wallpaper",
    "desktop_wallpaper_fit": "desktop_wallpaper",
    "sddm_login_wallpaper_path": "sddm_login_wallpaper",
    "sddm_login_wallpaper_fit": "sddm_login_wallpaper",
    "lockscreen_wallpaper_path": "lockscreen_wallpaper",
    "lockscreen_wallpaper_fit": "lockscreen_wallpaper",
    "browser_url_blocklist_list": "browser_url_blocklist",
    "browser_url_allowlist_list": "browser_url_blocklist",
    "browser_homepage_url": "browser_homepage",
    "browser_bookmarks_list": "browser_homepage",
    "browser_kerberos_sso_domains": "browser_kerberos_sso",
    "scheduled_shutdown_time": "scheduled_shutdown",
    "screen_lock_timeout_minutes": "screen_lock_autolock",
    "flatpak_remote_name": "flatpak_enabled",
    "flatpak_remote_url": "flatpak_enabled",
    "sudo_groups": "sudo_groups_enabled",
    "printers": "printers_enabled",
    "folder_redirection_share": "folder_redirection_enabled",
    "folder_redirection_folders": "folder_redirection_enabled",
    "folder_redirection_per_user_subdir": "folder_redirection_enabled",
    "folder_backup_folders": "folder_backup_enabled",
}


def load_policy_store(sysvol_gpo_dir: str | Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Load policies/*.json and links.json from SYSVOL linux-gpo directory."""
    base = Path(sysvol_gpo_dir)
    pol_dir = base / "policies"
    links_path = base / "links.json"

    policies: dict[str, dict[str, Any]] = {}
    if pol_dir.is_dir():
        for entry in sorted(pol_dir.glob("*.json")):
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    policies[entry.stem] = data
            except Exception:
                continue

    links: list[dict[str, Any]] = []
    if links_path.is_file():
        try:
            loaded = json.loads(links_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                links = [item for item in loaded if isinstance(item, dict)]
        except Exception:
            links = []

    return policies, links


def _match_ou_depth(target_id: str, ancestor_ous: list[str]) -> int:
    """Return 1-based OU depth if target_id matches an ancestor OU, else 0.

    `ancestor_ous` is ordered from root OU (index 0, depth 1) to leaf OU (depth N).
    Supports both canonical relative DNs ('ou=lab1,ou=workstations') and
    plain OU names ('workstations') for convenience.
    """
    tid = target_id.strip().lower()
    if not tid or not ancestor_ous:
        return 0
    if "=" in tid:
        for idx, anc in enumerate(ancestor_ous, start=1):
            if anc == tid:
                return idx
        return 0
    wanted_rdn = f"ou={tid}"
    for idx, anc in enumerate(ancestor_ous, start=1):
        leaf_rdn = anc.split(",", 1)[0].strip()
        if leaf_rdn == wanted_rdn:
            return idx
    return 0


def _match_link(
    link: dict[str, Any],
    scope: str,
    computer: ADPrincipal,
    user: ADPrincipal,
) -> tuple[bool, int, int]:
    """Evaluate if a link applies and return (matched, target_rank, ou_depth).

    target_rank: 1=ou, 2=group, 3=direct object (computer/user).
    """
    ttype = str(link.get("target_type") or "").strip().lower()
    tid = str(link.get("target_id") or "").strip().lower()
    if not ttype or not tid:
        return False, 9, 0

    if scope == "machine":
        if ttype == "ou":
            depth = _match_ou_depth(tid, computer.ancestor_ous)
            return (depth > 0), 1, depth
        if ttype == "group":
            return (tid in computer.groups), 2, 0
        if ttype in ("computer", "host", "machine"):
            return (bool(computer.name) and tid == computer.name.lower()), 3, 0
        return False, 9, 0

    # scope == "user"
    if ttype == "ou":
        depth = _match_ou_depth(tid, user.ancestor_ous)
        return (depth > 0), 1, depth
    if ttype == "group":
        return (tid in user.groups), 2, 0
    if ttype == "user":
        return (bool(user.name) and tid == user.name.lower()), 3, 0
    return False, 9, 0


def _merge_shared_resources(target: dict[tuple[str, str], dict[str, Any]], items: list[Any]) -> None:
    for sr in items:
        if not isinstance(sr, dict):
            continue
        proto = str(sr.get("protocol") or "smb").strip().lower()
        src = str(sr.get("source") or "").strip()
        if proto not in ("smb", "nfs") or not src:
            continue
        key = (proto, src.lower())
        if not sr.get("enabled", True):
            target.pop(key, None)
            continue
        entry: dict[str, Any] = {
            "protocol": proto,
            "name": str(sr.get("name") or src.rstrip("/").split("/")[-1]),
            "source": src,
            "mode": "rw" if str(sr.get("mode") or "ro").strip().lower() == "rw" else "ro",
        }
        if proto == "nfs":
            raw_sec = str(sr.get("sec") or "krb5").strip().lower()
            entry["sec"] = raw_sec if raw_sec in NFS_SEC_MODES else "krb5"
        target[key] = entry


def _merge_logon_scripts(target: dict[str, dict[str, str]], items: list[Any]) -> None:
    for sc in items:
        if not isinstance(sc, dict):
            continue
        raw_sn = str(sc.get("name") or "").strip()
        sname = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_sn).strip("._-")[:48]
        if not sname:
            continue
        skey = sname.lower()
        raw_st = str(sc.get("state") or "").strip().lower()
        if raw_st == "unset":
            continue
        is_on = (raw_st == "enabled") if raw_st in ("enabled", "disabled") else bool(sc.get("enabled", True))
        if not is_on:
            target.pop(skey, None)
            continue
        scode = str(sc.get("code") or "").replace("\r\n", "\n").replace("\r", "\n").rstrip()
        if scode:
            target[skey] = {
                "name": sname,
                "code": scode[:32768],
            }


def _merge_flatpak_apps(target: dict[str, dict[str, str]], items: list[Any]) -> None:
    for item in items:
        if isinstance(item, str):
            raw_id = item.strip()
            raw_state = "install"
        elif isinstance(item, dict):
            raw_id = str(item.get("id") or "").strip()
            raw_state = str(item.get("state") or "install").strip().lower()
        else:
            continue
        if not raw_id or not FLATPAK_ID_RE.match(raw_id):
            continue
        if raw_state == "unset":
            continue
        if raw_state not in ("install", "absent"):
            continue
        target[raw_id.lower()] = {
            "id": raw_id,
            "state": raw_state,
        }


def _merge_sudo_groups(target: dict[str, dict[str, Any]], items: list[Any]) -> None:
    for item in items:
        if isinstance(item, str):
            raw_grp = item.strip()
            nopasswd = False
            enabled = True
        elif isinstance(item, dict):
            raw_grp = str(item.get("group") or "").strip()
            nopasswd = bool(item.get("nopasswd", False))
            state = str(item.get("state") or "").strip().lower()
            if state == "unset":
                continue
            enabled = (state != "absent") if state in ("present", "absent") else bool(item.get("enabled", True))
        else:
            continue
        if not raw_grp or not SUDO_GROUP_RE.match(raw_grp):
            continue
        gkey = raw_grp.lower()
        if not enabled:
            target.pop(gkey, None)
            continue
        target[gkey] = {
            "group": raw_grp,
            "nopasswd": nopasswd,
        }


def _merge_printers(target: dict[str, dict[str, Any]], items: list[Any]) -> None:
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or not PRINTER_NAME_RE.match(name):
            continue
        pkey = name.lower()
        state = str(item.get("state") or "present").strip().lower()
        if state == "unset":
            continue
        if state == "absent" or item.get("enabled") is False:
            target.pop(pkey, None)
            continue
        uri = str(item.get("uri") or "").strip()
        if not uri or not PRINTER_URI_RE.match(uri):
            continue
        is_def = bool(item.get("default", False))
        if is_def:
            for prev in target.values():
                prev["default"] = False
        target[pkey] = {
            "name": name,
            "uri": uri,
            "location": str(item.get("location") or "").strip()[:80],
            "description": str(item.get("description") or "").strip()[:120],
            "default": is_def,
            "state": "present",
        }


def compute_rules_hash(rules: dict[str, Any]) -> str:
    """Compute a stable SHA-256 hash over canonical JSON of resolved rules."""
    canonical = json.dumps(rules, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_gpo(
    *,
    host: str,
    user: str,
    computer: ADPrincipal,
    user_principal: ADPrincipal,
    policies: dict[str, dict[str, Any]],
    links: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate all applicable GPOs and return the Contract v1 response object."""
    matched_entries: list[tuple[tuple[int, int, int, int, int], str, dict[str, Any]]] = []

    for idx, lnk in enumerate(links):
        if not lnk.get("enabled", True):
            continue
        gid = str(lnk.get("gpo_id") or "").strip()
        pol = policies.get(gid)
        if not pol:
            continue
        scope = str(pol.get("scope") or "user").strip().lower()
        if scope not in ("machine", "user"):
            scope = "user"
        matched, target_rank, ou_depth = _match_link(lnk, scope, computer, user_principal)
        if not matched:
            continue
        try:
            prio = int(lnk.get("priority", 100))
        except (TypeError, ValueError):
            prio = 100
        scope_rank = 0 if scope == "machine" else 1
        sort_key = (scope_rank, target_rank, ou_depth, prio, idx)
        matched_entries.append((sort_key, gid, pol, scope))

    matched_entries.sort(key=lambda item: item[0])

    merged_rules: dict[str, Any] = {}
    merged_shares: dict[tuple[str, str], dict[str, Any]] = {}
    merged_scripts: dict[str, dict[str, str]] = {}
    merged_flatpak: dict[str, dict[str, str]] = {}
    merged_sudo: dict[str, dict[str, Any]] = {}
    merged_printers: dict[str, dict[str, Any]] = {}
    applied_names: list[str] = []
    applied_ids: list[str] = []

    for _key, gid, pol, pol_scope in matched_entries:
        pol_rules = pol.get("rules") or {}
        if not isinstance(pol_rules, dict):
            continue

        ls_master = pol_rules.get("logon_scripts_enabled")
        if ls_master is False:
            merged_scripts.clear()

        fp_master = pol_rules.get("flatpak_enabled")
        if fp_master is False:
            merged_flatpak.clear()

        sudo_master = pol_rules.get("sudo_groups_enabled") if pol_scope == "machine" else None
        if sudo_master is False:
            merged_sudo.clear()

        prn_master = pol_rules.get("printers_enabled") if pol_scope == "machine" else None
        if prn_master is False:
            merged_printers.clear()

        for rk, rv in pol_rules.items():
            if rv is None:
                continue
            guard_key = DEPENDENT_GUARDS.get(rk)
            if guard_key and not pol_rules.get(guard_key):
                continue
            if rk in MACHINE_ONLY_RULES and pol_scope != "machine":
                continue

            if rk == "logon_scripts_enabled":
                merged_rules[rk] = bool(rv)
            elif rk == "flatpak_enabled":
                merged_rules[rk] = bool(rv)
            elif rk == "sudo_groups_enabled":
                merged_rules[rk] = bool(rv)
            elif rk == "printers_enabled":
                merged_rules[rk] = bool(rv)
            elif rk == "sddm_theme_style":
                style = str(rv).strip().lower()
                if style in SDDM_THEME_STYLES:
                    merged_rules[rk] = style
                # "" / unknown values = "not configured" -> inherit from lower-precedence GPOs
            elif rk in WALLPAPER_FIT_RULES:
                fit_mode = str(rv).strip().lower()
                if fit_mode in WALLPAPER_FIT_MODES:
                    merged_rules[rk] = fit_mode
            elif rk == "shared_resources" and isinstance(rv, list):
                _merge_shared_resources(merged_shares, rv)
            elif rk == "logon_scripts" and isinstance(rv, list):
                if ls_master is False:
                    continue
                _merge_logon_scripts(merged_scripts, rv)
            elif rk == "flatpak_apps" and isinstance(rv, list):
                if fp_master is False:
                    continue
                _merge_flatpak_apps(merged_flatpak, rv)
            elif rk == "sudo_groups" and isinstance(rv, list):
                if sudo_master is False:
                    continue
                _merge_sudo_groups(merged_sudo, rv)
            elif rk == "printers" and isinstance(rv, list):
                if prn_master is False:
                    continue
                _merge_printers(merged_printers, rv)
            elif rk == "folder_redirection_enabled":
                merged_rules[rk] = bool(rv)
                if rv is False:
                    merged_rules.pop("folder_redirection_share", None)
                    merged_rules.pop("folder_redirection_folders", None)
                    merged_rules.pop("folder_redirection_per_user_subdir", None)
            elif rk == "folder_redirection_share":
                sh_name = str(rv).strip().lstrip(".")
                if sh_name and SHARE_FOLDER_NAME_RE.match(sh_name):
                    merged_rules[rk] = sh_name
            elif rk == "folder_redirection_folders" and isinstance(rv, list):
                valid_f = list(dict.fromkeys(
                    str(f).strip().upper()
                    for f in rv
                    if str(f).strip().upper() in REDIRECTABLE_XDG_FOLDERS
                ))
                if valid_f:
                    merged_rules[rk] = valid_f
            elif rk == "folder_redirection_per_user_subdir":
                merged_rules[rk] = bool(rv)
            elif rk == "folder_backup_enabled":
                merged_rules[rk] = bool(rv)
                if rv is False:
                    merged_rules.pop("folder_backup_folders", None)
            elif rk == "folder_backup_folders" and isinstance(rv, list):
                valid_b = list(dict.fromkeys(
                    str(f).strip().upper()
                    for f in rv
                    if str(f).strip().upper() in REDIRECTABLE_XDG_FOLDERS
                ))
                if valid_b:
                    merged_rules[rk] = valid_b
            else:
                merged_rules[rk] = rv

        applied_ids.append(gid)
        applied_names.append(str(pol.get("name") or gid))

    if merged_shares:
        merged_rules["shared_resources"] = list(merged_shares.values())
    if merged_scripts:
        merged_rules["logon_scripts"] = list(merged_scripts.values())
    if merged_flatpak:
        merged_rules["flatpak_apps"] = list(merged_flatpak.values())
    if merged_sudo:
        merged_rules["sudo_groups"] = list(merged_sudo.values())
    if merged_printers:
        merged_rules["printers"] = list(merged_printers.values())

    return {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "host": host,
        "user": user,
        "policy_ids": applied_ids,
        "policies": applied_names,
        "policy": ", ".join(applied_names) if applied_names else "None",
        "rules": merged_rules,
        "rules_hash": compute_rules_hash(merged_rules),
    }


def evaluate_from_sysvol(
    *,
    sysvol_gpo_dir: str | Path,
    host: str,
    user: str,
    computer: ADPrincipal,
    user_principal: ADPrincipal,
) -> dict[str, Any]:
    """Convenience wrapper that loads SYSVOL policies/links and evaluates them."""
    policies, links = load_policy_store(sysvol_gpo_dir)
    return evaluate_gpo(
        host=host,
        user=user,
        computer=computer,
        user_principal=user_principal,
        policies=policies,
        links=links,
    )
