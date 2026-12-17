# SPDX-License-Identifier: GPL-3.0-or-later
"""Managed browser policy renderer (Chrome/Chromium + Contract v1 Firefox drop-in merger)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .config import AgentConfig


def _parse_url_list(raw_val: Any) -> list[str]:
    if not raw_val:
        return []
    out: list[str] = []
    for tok in re.split(r"[\r\n,;]+", str(raw_val)):
        t = tok.strip()
        if t and t not in out:
            out.append(t)
    return out


def _to_firefox_pattern(entry: str) -> str:
    t = entry.strip()
    if t == "*":
        return "<all_urls>"
    if "://" in t:
        return t.rstrip("/") + "/*" if t.count("/") < 3 else t
    dom = t.lstrip("*.").strip("/")
    return f"*://*.{dom}/*"


def _normalize_http_url(raw_url: str) -> str:
    u = str(raw_url or "").strip()
    if not u:
        return ""
    if u.startswith(("http://", "https://")):
        return u
    if "." in u and " " not in u and not u.startswith(("javascript:", "file:", "data:", "chrome:")):
        return f"https://{u}"
    return ""


def _parse_bookmarks(raw_val: Any) -> list[tuple[str, str]]:
    if not raw_val:
        return []
    out: list[tuple[str, str]] = []
    for raw_line in str(raw_val).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            name, url_raw = [p.strip() for p in line.split("|", 1)]
            url = _normalize_http_url(url_raw)
        else:
            url = _normalize_http_url(line)
            name = re.sub(r"^https?://", "", url).split("/")[0] if url else ""
        if url and name:
            out.append((name[:64], url))
    return out


def _write_json_atomic(path: Path, payload: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _parse_sso_domains(raw_val: Any, default_domain: str = "") -> list[str]:
    """Parse Kerberos SPNEGO trusted domains, falling back to the joined AD domain."""
    out: list[str] = []
    for tok in re.split(r"[\r\n,;\s]+", str(raw_val or "")):
        dom = tok.strip().lower()
        dom = re.sub(r"^https?://", "", dom).split("/")[0].split(":")[0]
        dom = dom.strip()
        if dom and re.fullmatch(r"(\*\.)?[a-z0-9.-]+", dom) and dom not in out:
            out.append(dom)
    if not out and default_domain:
        fallback = default_domain.strip().lower()
        if fallback and re.fullmatch(r"[a-z0-9.-]+", fallback):
            out.append(fallback)
    return out


def build_browser_policies(rules: dict[str, Any], *, domain: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert resolved GPO rules into (chrome_policy, firefox_policy) dicts."""
    chrome: dict[str, Any] = {}
    ff: dict[str, Any] = {}

    if rules.get("block_incognito"):
        chrome["IncognitoModeAvailability"] = 1
        ff["DisablePrivateBrowsing"] = True
    if rules.get("block_devtools"):
        chrome["DeveloperToolsAvailability"] = 2
        ff["DisableDeveloperTools"] = True
    if rules.get("block_add_person"):
        chrome["BrowserAddPersonEnabled"] = False
        chrome["BrowserGuestModeEnabled"] = False
        ff["BlockAboutProfiles"] = True
        ff["DisableProfileRefresh"] = True
        ff["DisableProfileImport"] = True
    if rules.get("safe_search"):
        chrome["ForceGoogleSafeSearch"] = True
        chrome["ForceYouTubeRestrict"] = 2
    if rules.get("disable_doh"):
        chrome["DnsOverHttpsMode"] = "off"
        ff["DNSOverHTTPS"] = {"Enabled": False, "Locked": True}
    if rules.get("block_extensions"):
        chrome["ExtensionInstallBlocklist"] = ["*"]
        ff["BlockAboutAddons"] = True
        ff["ExtensionSettings"] = {"*": {"installation_mode": "blocked"}}

    if rules.get("browser_url_blocklist"):
        blocked = _parse_url_list(rules.get("browser_url_blocklist_list"))
        allowed = _parse_url_list(rules.get("browser_url_allowlist_list"))
        if blocked:
            chrome["URLBlocklist"] = blocked
            wf: dict[str, Any] = {"Block": [_to_firefox_pattern(u) for u in blocked]}
            if allowed:
                chrome["URLAllowlist"] = allowed
                wf["Exceptions"] = [_to_firefox_pattern(u) for u in allowed]
            ff["WebsiteFilter"] = wf
        elif allowed:
            chrome["URLAllowlist"] = allowed

    if rules.get("browser_homepage"):
        hp = _normalize_http_url(str(rules.get("browser_homepage_url") or ""))
        if hp:
            chrome["HomepageLocation"] = hp
            chrome["HomepageIsNewTabPage"] = False
            chrome["ShowHomeButton"] = True
            chrome["NewTabPageLocation"] = hp
            chrome["RestoreOnStartup"] = 4
            chrome["RestoreOnStartupURLs"] = [hp]
            ff["Homepage"] = {"URL": hp, "Locked": True, "StartPage": "homepage"}
        bms = _parse_bookmarks(rules.get("browser_bookmarks_list"))
        if bms:
            managed = [{"toplevel_name": "Links"}, *[{"name": n, "url": u} for n, u in bms]]
            chrome["BookmarkBarEnabled"] = True
            chrome["ManagedBookmarks"] = managed
            ff["DisplayBookmarksToolbar"] = "always"
            ff["ManagedBookmarks"] = managed

    if rules.get("browser_kerberos_sso"):
        sso_domains = _parse_sso_domains(rules.get("browser_kerberos_sso_domains"), default_domain=domain)
        if sso_domains:
            chrome["AuthServerAllowlist"] = ",".join(d if d.startswith("*") else f"*.{d}" for d in sso_domains)
            ff["Authentication"] = {
                "SPNEGO": [d.lstrip("*.") for d in sso_domains],
                "AllowNonFQDN": {"SPNEGO": True},
                "Locked": True,
            }

    return chrome, ff


def merge_firefox_dropins(dropin_dir: str | Path, target_dirs: list[str | Path]) -> dict[str, Any]:
    """Merge sorted firefox-policies.d/*.json drop-ins (higher prefix wins) into policies.json.

    Extensions drop e.g. '20-<ext>.json' alongside Core's '10-core.json' and invoke
    `/usr/local/bin/linux-ad-gpo-merge-firefox` without clobbering core policies.
    """
    merged: dict[str, Any] = {}
    dpath = Path(dropin_dir)
    if dpath.is_dir():
        for entry in sorted(dpath.glob("*.json")):
            try:
                raw = json.loads(entry.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                pol = raw.get("policies") if isinstance(raw.get("policies"), dict) else raw
                for k, v in pol.items():
                    if isinstance(v, dict) and isinstance(merged.get(k), dict) and k != "WebsiteFilter":
                        merged[k] = {**merged[k], **v}
                    else:
                        merged[k] = v
            except Exception:
                continue

    wrapped = {"policies": merged}
    for tdir in target_dirs:
        p = Path(tdir)
        # Only write optional Gecko forks (firefox-esr, librewolf) if installed or explicitly created
        if p.name == "policies" and p.parent.name in ("firefox-esr", "librewolf"):
            fork = p.parent.name
            if not (p.parent.is_dir() or Path(f"/usr/lib/{fork}").is_dir()):
                continue
        _write_json_atomic(p / "policies.json", wrapped, mode=0o644)
    return merged


def apply_browser_policies(config: AgentConfig, rules: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Write Chrome/Chromium 10-linux-ad-gpo.json and Firefox 10-core.json + merge."""
    chrome_pol, ff_pol = build_browser_policies(rules, domain=config.domain)

    for cdir in config.chrome_policy_dirs:
        _write_json_atomic(Path(cdir) / "10-linux-ad-gpo.json", chrome_pol, mode=0o644)

    dropin_dir = config.firefox_dropin_dir
    dropin_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(dropin_dir, 0o755)
    _write_json_atomic(dropin_dir / "10-core.json", ff_pol, mode=0o644)

    merged_ff = merge_firefox_dropins(dropin_dir, config.firefox_policy_dirs)
    return chrome_pol, merged_ff
