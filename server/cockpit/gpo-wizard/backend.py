#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backend for the optional 'gpo-wizard' Cockpit plugin (R-08).

Self-contained guided GPO creator producing 100% standard SYSVOL GPO JSONs and links,
reusing plasma-gpo/backend.py primitives, loading optional neutral + extension-injected
presets from /etc/linux-ad-gpo/extensions.d/*.json, and detecting rule conflicts before save.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

# Reuse core SYSVOL / LDB helpers from plasma-gpo backend (no duplicated AD/SYSVOL code)
_HERE = Path(__file__).resolve().parent
_CORE_BACKEND_CANDS = [
    _HERE.parent / "plasma-gpo" / "backend.py",
    Path("/usr/share/cockpit/plasma-gpo/backend.py"),
]


def _load_core_backend():
    for cand in _CORE_BACKEND_CANDS:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("plasma_gpo_core_backend", cand)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise RuntimeError("plasma-gpo backend.py not found")


CORE = _load_core_backend()
POLICIES_DIR = CORE.POLICIES_DIR
LINKS_FILE = CORE.LINKS_FILE
EXTENSIONS_DIR = CORE.EXTENSIONS_DIR

# Allowed standard core GPO rule keys that gpo-wizard / extension presets may configure.
ALLOWED_WIZARD_RULE_KEYS: frozenset[str] = frozenset({
    # Machine scope
    "disable_tty",
    "disable_baloo",
    "kwin_low_effects",
    "disable_faillock",
    "faillock_deny",
    "faillock_unlock_time",
    "disable_sleep",
    "screen_off_minutes",
    "disable_bluetooth",
    "scheduled_shutdown",
    "scheduled_shutdown_time",
    "sddm_theme_style",
    # User scope: Kiosk & KCM
    "kiosk_unlocked_desktop",
    "kiosk_configure_locked",
    "kiosk_config_desktop",
    "kiosk_menuedit",
    "kiosk_movable_toolbars",
    "kiosk_editable_toolbars",
    "kiosk_run_command",
    "kiosk_shell_access",
    "block_terminal_apps",
    "kiosk_lock_screen",
    "screen_lock_autolock",
    "screen_lock_timeout_minutes",
    "kiosk_user_switching",
    "kiosk_start_new_session",
    "disable_discover",
    "block_systemsettings",
    "kcm_networkmanagement",
    "kcm_kscreen",
    "kcm_powerdevil",
    "kcm_users",
    "kcm_autostart",
    "block_usb_storage",
    "clean_downloads_on_login",
    # User scope: Browsers
    "block_incognito",
    "block_devtools",
    "block_add_person",
    "safe_search",
    "disable_doh",
    "block_extensions",
})

CORE_NEUTRAL_PRESETS: list[dict[str, Any]] = [
    {
        "id": "core-shared-workstation",
        "source": "core",
        "scope": "user",
        "label": {"en": "Shared Computer", "es": "Equipo Compartido"},
        "description": {
            "en": "Lock desktop layout, hide System Settings & Discover, block terminal/USB/incognito/extensions, and clean Downloads on login.",
            "es": "Bloquea escritorio, oculta Preferencias y Discover, bloquea terminal, USB, incógnito, extensiones y limpia Descargas al iniciar sesión.",
        },
        "suggested_name": {"en": "Shared Computer Policy", "es": "Política de Equipo Compartido"},
        "rules": {
            "kiosk_unlocked_desktop": True,
            "kiosk_configure_locked": True,
            "kiosk_config_desktop": True,
            "kiosk_menuedit": True,
            "kiosk_run_command": True,
            "block_terminal_apps": True,
            "disable_discover": True,
            "block_systemsettings": True,
            "block_usb_storage": True,
            "block_incognito": True,
            "block_devtools": True,
            "block_extensions": True,
            "disable_doh": True,
            "safe_search": True,
            "clean_downloads_on_login": True,
        },
    },
    {
        "id": "core-office-desktop",
        "source": "core",
        "scope": "user",
        "label": {"en": "Office Computer", "es": "Equipo de Oficina"},
        "description": {
            "en": "Clean managed desktop: keep panels neat, hide Discover, enforce AD DNS (no DoH) & SafeSearch, allow USB/settings.",
            "es": "Escritorio corporativo ordenado: paneles fijos, sin Discover, DNS de AD (sin DoH) y SafeSearch; permite USB.",
        },
        "suggested_name": {"en": "Office Desktop Policy", "es": "Política de Escritorio de Oficina"},
        "rules": {
            "kiosk_unlocked_desktop": True,
            "kiosk_menuedit": True,
            "disable_discover": True,
            "disable_doh": True,
            "safe_search": True,
            "screen_lock_autolock": True,
            "screen_lock_timeout_minutes": 10,
        },
    },
    {
        "id": "core-unrestricted",
        "source": "core",
        "scope": "user",
        "label": {"en": "Unrestricted (Admins / Power Users)", "es": "Sin Restricciones (Admins / Avanzados)"},
        "description": {
            "en": "Explicitly unlocks Kiosk, terminal, System Settings, USB, and browser restrictions to override parent OU policies.",
            "es": "Desbloquea explícitamente Kiosk, terminal, Preferencias, USB y navegador para anular políticas de OUs superiores.",
        },
        "suggested_name": {"en": "Unrestricted Profile", "es": "Perfil Sin Restricciones"},
        "rules": {
            "kiosk_unlocked_desktop": False,
            "kiosk_configure_locked": False,
            "kiosk_config_desktop": False,
            "kiosk_menuedit": False,
            "kiosk_run_command": False,
            "block_terminal_apps": False,
            "disable_discover": False,
            "block_systemsettings": False,
            "block_usb_storage": False,
            "block_incognito": False,
            "block_devtools": False,
            "block_extensions": False,
        },
    },
    {
        "id": "core-machine-baseline",
        "source": "core",
        "scope": "machine",
        "label": {"en": "Workstation Power & Speed", "es": "Rendimiento y Energía de Equipos"},
        "description": {
            "en": "Prevent automatic sleep, turn off idle screen after 15 min, disable Baloo indexing, and reduce KWin overhead.",
            "es": "Evita suspensión automática, apaga pantalla tras 15 min, desactiva Baloo y reduce efectos de KWin.",
        },
        "suggested_name": {"en": "Workstation Power & Speed Baseline", "es": "Base de Energía y Rendimiento"},
        "rules": {
            "disable_baloo": True,
            "kwin_low_effects": True,
            "disable_sleep": True,
            "screen_off_minutes": 15,
        },
    },
]


def _normalize_i18n_field(val: Any, fallback: str = "") -> dict[str, str]:
    if isinstance(val, dict):
        en = str(val.get("en") or val.get("es") or fallback).strip()
        es = str(val.get("es") or val.get("en") or fallback).strip()
        return {"en": en, "es": es}
    txt = str(val or fallback).strip()
    return {"en": txt, "es": txt}


def sanitize_wizard_rules(raw_rules: Any) -> dict[str, Any]:
    if not isinstance(raw_rules, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in raw_rules.items():
        if k not in ALLOWED_WIZARD_RULE_KEYS or v is None:
            continue
        if k in ("faillock_deny", "faillock_unlock_time", "screen_off_minutes", "screen_lock_timeout_minutes"):
            try:
                clean[k] = max(0, min(86400, int(v)))
            except (TypeError, ValueError):
                continue
        elif k == "scheduled_shutdown_time":
            m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(v).strip())
            if m:
                clean[k] = f"{int(m.group(1)):02d}:{m.group(2)}"
        elif k == "sddm_theme_style":
            st = str(v).strip().lower()
            if st in ("dark", "light", "split"):
                clean[k] = st
        elif isinstance(v, bool):
            clean[k] = v
    return clean


def load_extension_presets(extensions_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Load optional Contract v1 ``wizard_presets`` from /etc/linux-ad-gpo/extensions.d/*.json."""
    ext_dir = Path(extensions_dir or EXTENSIONS_DIR)
    presets: list[dict[str, Any]] = []
    if not ext_dir.is_dir():
        return presets

    for entry in sorted(ext_dir.glob("*.json")):
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        ext_name = str(data.get("name") or data.get("id") or entry.stem).strip()
        raw_presets = data.get("wizard_presets")
        if not isinstance(raw_presets, list):
            continue
        for idx, p in enumerate(raw_presets[:10]):
            if not isinstance(p, dict):
                continue
            scope = str(p.get("scope") or "user").strip().lower()
            if scope not in ("machine", "user"):
                continue
            rules = sanitize_wizard_rules(p.get("rules"))
            if not rules:
                continue
            pid = CORE.slugify(p.get("id") or f"{entry.stem}-preset-{idx + 1}")
            lbl = _normalize_i18n_field(p.get("label"), pid)
            desc = _normalize_i18n_field(p.get("description"), "")
            s_name = _normalize_i18n_field(p.get("suggested_name") or p.get("label"), lbl["en"])
            presets.append({
                "id": f"ext-{pid}",
                "source": ext_name,
                "scope": scope,
                "label": lbl,
                "description": desc,
                "suggested_name": s_name,
                "suggested_ou": str(p.get("suggested_ou") or "").strip(),
                "rules": rules,
            })
    return presets


def detect_conflicts(
    *,
    scope: str,
    target_type: str,
    target_id: str,
    rules: dict[str, Any],
    gpos: list[dict[str, Any]],
    links: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect overlapping rules on existing enabled GPOs linked to the same AD target."""
    if not target_type or not target_id or not rules:
        return []
    tt = target_type.strip().lower()
    tid = target_id.strip().lower()
    gpo_map = {g["id"]: g for g in gpos}
    conflicts: list[dict[str, Any]] = []

    for lnk in links:
        if lnk.get("enabled", True) is False:
            continue
        if str(lnk.get("target_type") or "").strip().lower() != tt:
            continue
        if str(lnk.get("target_id") or "").strip().lower() != tid:
            continue
        existing = gpo_map.get(str(lnk.get("gpo_id") or ""))
        if not existing or str(existing.get("scope") or "user").lower() != scope:
            continue
        ex_rules = existing.get("rules") or {}
        for rk, new_val in sorted(rules.items()):
            if rk in ex_rules and ex_rules[rk] != new_val:
                conflicts.append({
                    "gpo_id": existing["id"],
                    "gpo_name": existing.get("name") or existing["id"],
                    "key": rk,
                    "existing_value": ex_rules[rk],
                    "new_value": new_val,
                })
    return conflicts


def build_state() -> dict[str, Any]:
    CORE.POLICIES_DIR = POLICIES_DIR
    CORE.LINKS_FILE = LINKS_FILE
    base_dn = CORE.get_base_dn()

    ous = []
    for r in CORE.ldb_query("(objectClass=organizationalUnit)", ["ou", "dn"], base_dn=base_dn):
        name = (r.get("ou") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if name and name.lower() != "domain controllers" and dn:
            rdn = CORE.rel_dn(dn, base_dn)
            ous.append({"id": rdn.lower(), "label": rdn, "_dn": dn.lower()})

    groups = []
    for r in CORE.ldb_query("(objectClass=group)", ["cn", "dn"], base_dn=base_dn):
        cn = (r.get("cn") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if cn and "cn=builtin" not in dn.lower() and cn.lower() not in CORE.SYS_GROUPS:
            groups.append({"id": cn.lower(), "label": cn})

    computers, comp_dns = [], []
    for r in CORE.ldb_query("(&(objectCategory=computer)(objectClass=computer))", ["cn", "dn"], base_dn=base_dn):
        cn = (r.get("cn") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if cn and "ou=domain controllers" not in dn.lower():
            computers.append({"id": cn.lower(), "label": cn})
            comp_dns.append(dn.lower())

    users, user_dns = [], []
    for r in CORE.ldb_query("(&(objectClass=user)(!(objectClass=computer)))", ["sAMAccountName", "dn"], base_dn=base_dn):
        sam = (r.get("samaccountname") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if sam and not sam.endswith("$") and not sam.lower().startswith("dns-") and sam.lower() not in CORE.SYS_USERS:
            users.append({"id": sam.lower(), "label": sam})
            if dn:
                user_dns.append(dn.lower())

    for ou in ous:
        suffix = "," + ou.pop("_dn")
        ou["computer_count"] = sum(1 for d in comp_dns if d.endswith(suffix))
        ou["user_count"] = sum(1 for d in user_dns if d.endswith(suffix))

    return {
        "ok": True,
        "domain": CORE.DOMAIN,
        "gpos": CORE.list_gpos(),
        "links": CORE.read_links(),
        "presets": [*CORE_NEUTRAL_PRESETS, *load_extension_presets(EXTENSIONS_DIR)],
        "tree": {
            "ou": sorted(ous, key=lambda x: x["label"].lower()),
            "group": sorted(groups, key=lambda x: x["id"]),
            "computer": sorted(computers, key=lambda x: x["id"]),
            "user": sorted(users, key=lambda x: x["id"]),
        },
    }


def create_and_link(payload_str: str) -> dict[str, Any]:
    """Create a 100% standard SYSVOL GPO and optionally link it in one atomic workflow."""
    CORE.POLICIES_DIR = POLICIES_DIR
    CORE.LINKS_FILE = LINKS_FILE
    data = json.loads(payload_str or "{}")
    name = str(data.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "Policy name is required."}
    scope = "machine" if str(data.get("scope") or "user").strip().lower() == "machine" else "user"
    rules = sanitize_wizard_rules(data.get("rules"))
    if not rules:
        return {"ok": False, "error": "Select at least one rule before creating the policy."}

    link_now = bool(data.get("link_now", True))
    target_type = str(data.get("target_type") or "").strip().lower()
    target_id = str(data.get("target_id") or "").strip().lower()
    target_label = str(data.get("target_label") or target_id).strip()

    if link_now:
        if not target_type or not target_id:
            return {"ok": False, "error": "Choose an Active Directory target (or disable linking)."}
        if not CORE.is_link_scope_compatible(scope, target_type):
            return {
                "ok": False,
                "error": f"Incompatible scope: a '{scope}' policy cannot be linked to '{target_type}'.",
            }

    base_id = CORE.slugify(name)
    gpo_id = base_id
    existing_ids = {g["id"] for g in CORE.list_gpos()}
    suffix = 2
    while gpo_id in existing_ids:
        gpo_id = f"{base_id}-{suffix}"
        suffix += 1

    os.makedirs(POLICIES_DIR, exist_ok=True)
    gpo_obj = {"name": name, "scope": scope, "rules": rules}
    CORE.write_json_atomic(os.path.join(POLICIES_DIR, f"{gpo_id}.json"), gpo_obj)

    linked = False
    if link_now:
        links = CORE.read_links()
        links.append({
            "id": f"lnk-{int(time.time() * 1000)}",
            "target_type": target_type,
            "target_id": target_id,
            "target_label": target_label,
            "gpo_id": gpo_id,
            "enabled": True,
        })
        CORE.write_json_atomic(LINKS_FILE, links)
        linked = True

    CORE.audit_record(
        "wizard_create",
        gpo_id,
        True,
        {"scope": scope, "linked": linked, "target_type": target_type if linked else "", "target_id": target_id if linked else ""},
    )
    return {"ok": True, "id": gpo_id, "name": name, "scope": scope, "linked": linked}


def check_conflicts_cmd(payload_str: str) -> dict[str, Any]:
    CORE.POLICIES_DIR = POLICIES_DIR
    CORE.LINKS_FILE = LINKS_FILE
    data = json.loads(payload_str or "{}")
    scope = "machine" if str(data.get("scope") or "user").strip().lower() == "machine" else "user"
    rules = sanitize_wizard_rules(data.get("rules"))
    conflicts = detect_conflicts(
        scope=scope,
        target_type=str(data.get("target_type") or ""),
        target_id=str(data.get("target_id") or ""),
        rules=rules,
        gpos=CORE.list_gpos(),
        links=CORE.read_links(),
    )
    return {"ok": True, "conflicts": conflicts}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    if cmd == "state":
        print(json.dumps(build_state(), ensure_ascii=False))
    elif cmd == "check_conflicts":
        print(json.dumps(check_conflicts_cmd(sys.argv[2] if len(sys.argv) > 2 else "{}"), ensure_ascii=False))
    elif cmd == "create_and_link":
        print(json.dumps(create_and_link(sys.argv[2] if len(sys.argv) > 2 else "{}"), ensure_ascii=False))
    else:
        print(json.dumps({"ok": False, "error": f"Unknown command: {cmd}"}))
