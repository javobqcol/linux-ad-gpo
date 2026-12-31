#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backend for the neutral 'plasma-gpo' Cockpit plugin (linux-ad-gpo).

Reads /etc/linux-ad-gpo/server.conf, manages SYSVOL linux-gpo policies & links,
discovers AD OUs/groups/computers/users, SMB/NFS shares, wallpapers, host inventory,
and registered Contract v1 extensions, recording changes to audit.jsonl.
"""

from __future__ import annotations

import base64
import configparser
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

APP_ROOT = os.environ.get("LINUX_AD_GPO_APP_ROOT", "/opt/linux-ad-gpo")
for _cand in (APP_ROOT, str(Path(__file__).resolve().parents[3])):
    if os.path.isdir(os.path.join(_cand, "server", "api")) and _cand not in sys.path:
        sys.path.insert(0, _cand)

CONF_FILE = os.environ.get("LINUX_AD_GPO_CONF", "/etc/linux-ad-gpo/server.conf")
SAM_LDB = "/var/lib/samba/private/sam.ldb"
SMB_CONF = "/etc/samba/smb.conf"
SMB_SHARES_CONF = "/etc/samba/shares.conf"
NFS_EXPORTS = "/etc/exports"
NFS_EXPORTS_DIR = "/etc/exports.d"
NFS_SEC_MODES = frozenset({"krb5", "krb5i", "krb5p", "sys"})

SKIP_SMB_SHARES = frozenset({"global", "netlogon", "sysvol", "profiles", "printers", "print$", "ipc$", "wallpapers"})
WALLPAPER_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
MAX_WALLPAPER_BYTES = 12 * 1024 * 1024
FLATPAK_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$")
SUDO_GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")
PRINTER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
PRINTER_URI_RE = re.compile(r"^(ipps?|socket|lpd)://[A-Za-z0-9._:@%/-]{3,240}$")
REDIRECTABLE_XDG_FOLDERS = frozenset({"DESKTOP", "DOCUMENTS", "DOWNLOAD", "PICTURES", "MUSIC", "VIDEOS"})
SHARE_FOLDER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")
FLATHUB_SEARCH_URL = "https://flathub.org/api/v2/search"

# Neutral built-in catalog used for empty-query quick picks and offline/air-gapped fallback (R-23).
BUILTIN_FLATPAK_CATALOG: list[dict] = [
    {"id": "org.libreoffice.LibreOffice", "name": "LibreOffice", "summary": "Office productivity suite (Writer, Calc, Impress)", "verified": True},
    {"id": "org.gimp.GIMP", "name": "GIMP", "summary": "Image creation and photo editing", "verified": True},
    {"id": "org.inkscape.Inkscape", "name": "Inkscape", "summary": "Vector graphics editor (SVG)", "verified": True},
    {"id": "org.kde.krita", "name": "Krita", "summary": "Digital painting and illustration", "verified": True},
    {"id": "org.videolan.VLC", "name": "VLC", "summary": "Cross-platform multimedia player", "verified": True},
    {"id": "org.blender.Blender", "name": "Blender", "summary": "3D modeling, animation, and rendering", "verified": True},
    {"id": "org.audacityteam.Audacity", "name": "Audacity", "summary": "Multi-track audio editor and recorder", "verified": True},
    {"id": "com.obsproject.Studio", "name": "OBS Studio", "summary": "Screen recording and live streaming", "verified": True},
    {"id": "org.kde.kdenlive", "name": "Kdenlive", "summary": "Non-linear video editor", "verified": True},
    {"id": "com.vscodium.codium", "name": "VSCodium", "summary": "Open-source code editor", "verified": True},
    {"id": "org.mozilla.firefox", "name": "Firefox", "summary": "Open-source web browser", "verified": True},
    {"id": "org.chromium.Chromium", "name": "Chromium", "summary": "Open-source web browser", "verified": True},
    {"id": "com.brave.Browser", "name": "Brave", "summary": "Privacy-focused web browser", "verified": True},
    {"id": "org.mozilla.Thunderbird", "name": "Thunderbird", "summary": "Email and calendar client", "verified": True},
    {"id": "org.keepassxc.KeePassXC", "name": "KeePassXC", "summary": "Offline password manager", "verified": True},
    {"id": "org.kde.okular", "name": "Okular", "summary": "Universal PDF and document viewer", "verified": True},
    {"id": "org.kde.kate", "name": "Kate", "summary": "Advanced text editor", "verified": True},
    {"id": "org.filezillaproject.Filezilla", "name": "FileZilla", "summary": "FTP / SFTP file transfer client", "verified": True},
    {"id": "com.jgraph.drawio.desktop", "name": "draw.io", "summary": "Flowchart and diagram editor", "verified": True},
    {"id": "com.nextcloud.desktopclient.nextcloud", "name": "Nextcloud Desktop", "summary": "File synchronization client", "verified": True},
]

SYS_USERS = frozenset({"administrator", "guest", "krbtgt"})
SYS_GROUPS = frozenset({
    "domain users", "domain admins", "domain guests", "domain computers", "domain controllers",
    "enterprise admins", "schema admins", "group policy creator owners", "cert publishers",
    "ras and ias servers", "denied rodc password replication group",
    "allowed rodc password replication group", "enterprise read-only domain controllers",
    "read-only domain controllers", "dnsadmins", "dnsupdateproxy", "protected users",
})


def load_server_conf() -> dict[str, str]:
    cfg: dict[str, str] = {}
    if os.path.isfile(CONF_FILE):
        with open(CONF_FILE, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


_CFG = load_server_conf()
_FQDN = socket.getfqdn()
_DEF_DOM = _FQDN.split(".", 1)[1].lower() if "." in _FQDN else "ad.example.internal"
DOMAIN = (_CFG.get("DOMAIN") or _DEF_DOM).strip().lower()
DC_HOSTNAME = (_CFG.get("DC_HOSTNAME") or socket.gethostname().split(".", 1)[0]).strip().lower()
DC_FQDN = f"{DC_HOSTNAME}.{DOMAIN}"
BASE_DIR = _CFG.get("SYSVOL_GPO_DIR") or f"/var/lib/samba/sysvol/{DOMAIN}/linux-gpo"
POLICIES_DIR = os.path.join(BASE_DIR, "policies")
LINKS_FILE = os.path.join(BASE_DIR, "links.json")
INVENTORY_DIR = _CFG.get("INVENTORY_DIR") or "/var/lib/linux-ad-gpo/inventory"
WALLPAPER_DIR = _CFG.get("WALLPAPERS_DIR") or "/srv/samba/wallpapers"
EXTENSIONS_DIR = _CFG.get("EXTENSIONS_DIR") or "/etc/linux-ad-gpo/extensions.d"
AUDIT_LOG = _CFG.get("AUDIT_LOG_PATH") or "/var/log/linux-ad-gpo/audit.jsonl"
ADDONS_ROOT = os.environ.get("LINUX_AD_GPO_ADDONS_DIR") or "/opt/linux-ad-gpo/cockpit-addons"
COCKPIT_ROOT = os.environ.get("LINUX_AD_GPO_COCKPIT_DIR") or "/usr/share/cockpit"
OPTIONAL_ADDONS = ("gpo-wizard", "client-deploy", "server-ops")


def audit_record(action: str, target: str = "", ok_flag: bool = True, details: dict | None = None) -> None:
    actor = os.environ.get("SUDO_USER") or os.environ.get("USER") or "cockpit-admin"
    entry = {
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "action": f"gpo.{action}",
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


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(text or "").strip().lower()).strip("-")
    return s or f"gpo-{int(time.time())}"


def write_json_atomic(path: str, payload) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, path)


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
            k, b64 = line.split(":: ", 1)
            try:
                v = base64.b64decode(b64.strip()).decode("utf-8", errors="replace")
            except Exception:
                v = b64.strip()
        elif ": " in line:
            k, v = line.split(": ", 1)
        else:
            continue
        cur.setdefault(k.strip().lower(), []).append(v.strip())
    if cur:
        records.append(cur)
    return records


def ldb_query(ldap_filter: str, attrs: list[str], base_dn: str | None = None, scope: str | None = None) -> list[dict[str, list[str]]]:
    if not os.path.exists(SAM_LDB):
        return []
    cmd = ["ldbsearch", "-H", SAM_LDB]
    if base_dn is not None:
        cmd += ["-b", base_dn]
    if scope:
        cmd += ["-s", scope]
    cmd += [ldap_filter, *attrs]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return parse_ldif(res.stdout) if res.returncode == 0 else []


def get_base_dn() -> str:
    for r in ldb_query("(objectClass=*)", ["defaultNamingContext"], base_dn="", scope="base"):
        if r.get("defaultnamingcontext"):
            return r["defaultnamingcontext"][0]
    return ",".join(f"DC={p}" for p in DOMAIN.split(".") if p)


def rel_dn(dn: str, base_dn: str) -> str:
    suffix = "," + base_dn
    return dn[: -len(suffix)] if base_dn and dn.lower().endswith(suffix.lower()) else dn


def read_links() -> list[dict]:
    if os.path.isfile(LINKS_FILE):
        try:
            data = json.loads(Path(LINKS_FILE).read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def list_gpos() -> list[dict]:
    gpos = []
    os.makedirs(POLICIES_DIR, exist_ok=True)
    for fname in sorted(os.listdir(POLICIES_DIR)):
        if fname.endswith(".json"):
            try:
                d = json.loads(Path(POLICIES_DIR, fname).read_text(encoding="utf-8"))
                gpos.append({
                    "id": fname[:-5],
                    "name": d.get("name", fname[:-5]),
                    "scope": d.get("scope", "user"),
                    "rules": d.get("rules", {}),
                })
            except Exception:
                pass
    return gpos


def discover_wallpapers() -> list[str]:
    if not os.path.isdir(WALLPAPER_DIR):
        return []
    return [
        fn for fn in sorted(os.listdir(WALLPAPER_DIR))
        if os.path.isfile(os.path.join(WALLPAPER_DIR, fn)) and os.path.splitext(fn)[1].lower() in WALLPAPER_EXTS
    ]


def _parse_bool(val, default: bool = False) -> bool:
    if val is None:
        return default
    v = str(val).strip().lower()
    if v in ("yes", "true", "1", "on"):
        return True
    if v in ("no", "false", "0", "off"):
        return False
    return default


def discover_shares() -> list[dict]:
    shares: list[dict] = []
    seen_smb: set[str] = set()
    for smb_path in (SMB_CONF, SMB_SHARES_CONF):
        if not os.path.isfile(smb_path):
            continue
        cp = configparser.RawConfigParser(interpolation=None, strict=False)
        try:
            with open(smb_path, "r", encoding="utf-8", errors="replace") as fh:
                cp.read_file(fh)
            for sec in cp.sections():
                sec_name = sec.strip()
                if sec_name.lower() in SKIP_SMB_SHARES or sec_name.lower() in seen_smb:
                    continue
                sec_path = cp.get(sec, "path", fallback="").strip()
                if not sec_path:
                    continue
                seen_smb.add(sec_name.lower())
                if cp.has_option(sec, "read only"):
                    ro = _parse_bool(cp.get(sec, "read only"), True)
                elif cp.has_option(sec, "writable"):
                    ro = not _parse_bool(cp.get(sec, "writable"), False)
                else:
                    ro = True
                shares.append({
                    "protocol": "smb",
                    "name": sec_name,
                    "source": f"//{DC_FQDN}/{sec_name}",
                    "server_mode": "ro" if ro else "rw",
                })
        except Exception:
            pass

    def _scan_nfs(fpath: str) -> None:
        if not os.path.isfile(fpath):
            return
        try:
            for raw_line in Path(fpath).read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.split("#", 1)[0].strip()
                parts = line.split()
                if not parts or not parts[0].startswith("/"):
                    continue
                exp_path = parts[0].strip('"')
                mode = "rw" if re.search(r"\brw\b", " ".join(parts[1:])) else "ro"
                shares.append({
                    "protocol": "nfs",
                    "name": os.path.basename(exp_path.rstrip("/")) or "nfs-share",
                    "source": f"{DC_FQDN}:{exp_path}",
                    "server_mode": mode,
                })
        except Exception:
            pass

    _scan_nfs(NFS_EXPORTS)
    if os.path.isdir(NFS_EXPORTS_DIR):
        for fn in sorted(os.listdir(NFS_EXPORTS_DIR)):
            if fn.endswith(".exports"):
                _scan_nfs(os.path.join(NFS_EXPORTS_DIR, fn))
    return shares


def read_inventory() -> list[dict]:
    items = []
    if not os.path.isdir(INVENTORY_DIR):
        return items
    for fname in sorted(os.listdir(INVENTORY_DIR)):
        if fname.endswith(".json"):
            try:
                data = json.loads(Path(INVENTORY_DIR, fname).read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("host", fname[:-5])
                    items.append(data)
            except Exception:
                items.append({"host": fname[:-5], "ok": False, "error": "Invalid JSON"})
    return items


def list_extensions() -> list[dict]:
    items = []
    if not os.path.isdir(EXTENSIONS_DIR):
        return items
    for fname in sorted(os.listdir(EXTENSIONS_DIR)):
        if fname.endswith(".json"):
            try:
                data = json.loads(Path(EXTENSIONS_DIR, fname).read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("name"):
                    items.append(data)
            except Exception:
                pass
    return items


def list_addons() -> list[dict]:
    """List optional Cockpit addons staged under ADDONS_ROOT and their enabled status."""
    items = []
    for name in OPTIONAL_ADDONS:
        src = Path(ADDONS_ROOT) / name
        dst = Path(COCKPIT_ROOT) / name
        items.append({
            "id": name,
            "available": src.is_dir(),
            "enabled": dst.exists() or dst.is_symlink(),
        })
    return items


def set_addon_enabled(addon_id: str, enabled: bool) -> dict:
    """Enable or disable a staged optional Cockpit addon safely via symlink."""
    addon = str(addon_id or "").strip().lower()
    if addon not in OPTIONAL_ADDONS:
        return {"ok": False, "error": f"Unknown optional addon: {addon}"}
    src = Path(ADDONS_ROOT) / addon
    dst = Path(COCKPIT_ROOT) / addon
    if enabled:
        if not src.is_dir():
            return {"ok": False, "error": f"Addon source not staged at {src}"}
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and not dst.is_symlink():
            shutil.rmtree(dst)
        elif dst.is_symlink():
            dst.unlink()
        os.symlink(str(src), str(dst))
    else:
        if dst.is_symlink():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
    audit_record("set_addon_enabled", addon, True, {"enabled": bool(enabled)})
    return {"ok": True, "addon": addon, "enabled": bool(enabled), "addons": list_addons()}


STARTER_GPOS = {
    "01-workstation-baseline": {
        "name": "01 - Workstation Power & Performance Baseline",
        "scope": "machine",
        "rules": {
            "disable_baloo": True,
            "kwin_low_effects": True,
            "disable_sleep": True,
            "screen_off_minutes": 15,
        },
    },
    "02-standard-desktop": {
        "name": "02 - Standard Managed Desktop (KDE Plasma 6)",
        "scope": "user",
        "rules": {
            "kiosk_unlocked_desktop": True,
            "kiosk_configure_locked": True,
            "kiosk_menuedit": True,
            "disable_discover": True,
            "block_incognito": True,
            "disable_doh": True,
        },
    },
    "03-unrestricted-profile": {
        "name": "03 - Unrestricted Profile (Admins / Power Users)",
        "scope": "user",
        "rules": {
            "kiosk_unlocked_desktop": False,
            "kiosk_configure_locked": False,
            "kiosk_menuedit": False,
            "disable_discover": False,
            "block_systemsettings": False,
            "block_terminal_apps": False,
            "block_usb_storage": False,
            "block_incognito": False,
        },
    },
}


def seed_starter() -> None:
    os.makedirs(POLICIES_DIR, exist_ok=True)
    for gid, obj in STARTER_GPOS.items():
        path = os.path.join(POLICIES_DIR, f"{gid}.json")
        if not os.path.exists(path):
            write_json_atomic(path, obj)
    audit_record("seed_starter", "starter-gpos", True)


def get_state() -> None:
    base_dn = get_base_dn()
    ous = []
    for r in ldb_query("(objectClass=organizationalUnit)", ["ou", "dn"], base_dn=base_dn):
        name = (r.get("ou") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if name and name.lower() != "domain controllers" and dn:
            rdn = rel_dn(dn, base_dn)
            ous.append({"id": rdn.lower(), "label": rdn, "_dn": dn.lower()})

    groups = []
    for r in ldb_query("(objectClass=group)", ["cn", "dn"], base_dn=base_dn):
        cn = (r.get("cn") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if cn and "cn=builtin" not in dn.lower() and cn.lower() not in SYS_GROUPS:
            groups.append({"id": cn.lower(), "label": cn})

    computers = []
    comp_dns: list[str] = []
    comp_enabled: dict[str, bool] = {}
    for r in ldb_query("(&(objectCategory=computer)(objectClass=computer))", ["cn", "dn", "userAccountControl"], base_dn=base_dn):
        cn = (r.get("cn") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        try:
            uac = int((r.get("useraccountcontrol") or ["0"])[0])
        except ValueError:
            uac = 0
        if cn and "ou=domain controllers" not in dn.lower():
            computers.append({"id": cn.lower(), "label": cn})
            comp_dns.append(dn.lower())
            comp_enabled[cn.lower()] = not bool(uac & 0x0002)

    inv_items = read_inventory()
    for item in inv_items:
        hkey = str(item.get("host") or "").strip().lower()
        if hkey in comp_enabled:
            item["ad_enabled"] = comp_enabled[hkey]
        else:
            item["ad_enabled"] = None

    users = []
    user_dns: list[str] = []
    for r in ldb_query("(&(objectClass=user)(!(objectClass=computer)))", ["sAMAccountName", "dn"], base_dn=base_dn):
        sam = (r.get("samaccountname") or [""])[0]
        dn = (r.get("dn") or [""])[0]
        if sam and not sam.endswith("$") and not sam.lower().startswith("dns-") and sam.lower() not in SYS_USERS:
            users.append({"id": sam.lower(), "label": sam})
            if dn:
                user_dns.append(dn.lower())

    for ou in ous:
        suffix = "," + ou.pop("_dn")
        ou["computer_count"] = sum(1 for d in comp_dns if d.endswith(suffix))
        ou["user_count"] = sum(1 for d in user_dns if d.endswith(suffix))

    print(json.dumps({
        "ok": True,
        "domain": DOMAIN,
        "dc_fqdn": DC_FQDN,
        "gpos": list_gpos(),
        "links": read_links(),
        "inventory": inv_items,
        "shares": discover_shares(),
        "wallpapers": discover_wallpapers(),
        "extensions": list_extensions(),
        "addons": list_addons(),
        "tree": {
            "ou": sorted(ous, key=lambda x: x["label"].lower()),
            "group": sorted(groups, key=lambda x: x["id"]),
            "computer": sorted(computers, key=lambda x: x["id"]),
            "user": sorted(users, key=lambda x: x["id"]),
        },
    }, ensure_ascii=False))


def _sanitize_shared_resources(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    cleaned, seen = [], set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        proto = str(item.get("protocol") or "smb").strip().lower()
        source = str(item.get("source") or "").strip()
        if proto not in ("smb", "nfs") or not source or any(c in source for c in ("\n", "\r", "\x00", ";", "`", "$")):
            continue
        name = re.sub(r"[^A-Za-z0-9._ -]", "", str(item.get("name") or source.rstrip("/").split("/")[-1]).strip()).strip().lstrip(".")
        if not name:
            continue
        key = (proto, source.lower())
        if key in seen:
            continue
        seen.add(key)
        entry = {
            "protocol": proto, "name": name[:64], "source": source,
            "mode": "rw" if str(item.get("mode") or "ro").strip().lower() == "rw" else "ro",
            "enabled": bool(item.get("enabled", True)),
        }
        if proto == "nfs":
            raw_sec = str(item.get("sec") or "krb5").strip().lower()
            entry["sec"] = raw_sec if raw_sec in NFS_SEC_MODES else "krb5"
        cleaned.append(entry)
    return cleaned


def _sanitize_logon_scripts(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    clean, seen = [], set()
    for item in raw_list[:20]:
        if not isinstance(item, dict):
            continue
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(item.get("name") or "").strip()).strip("._-")[:48]
        code = str(item.get("code") or "").replace("\r\n", "\n").replace("\r", "\n").rstrip()
        state = str(item.get("state") or "enabled").strip().lower()
        if state not in ("enabled", "disabled", "unset"):
            state = "enabled"
        if not name or (state == "enabled" and not code) or name.lower() in seen:
            continue
        seen.add(name.lower())
        clean.append({"name": name, "code": code[:32768], "state": state, "enabled": state == "enabled"})
    return clean


def _sanitize_flatpak_apps(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    clean, seen = [], set()
    for item in raw_list[:100]:
        if isinstance(item, str):
            app_id, state = item.strip(), "install"
        elif isinstance(item, dict):
            app_id = str(item.get("id") or "").strip()
            state = str(item.get("state") or "install").strip().lower()
        else:
            continue
        if not app_id or not FLATPAK_ID_RE.match(app_id) or state not in ("install", "absent", "unset"):
            continue
        if app_id.lower() in seen:
            continue
        seen.add(app_id.lower())
        clean.append({"id": app_id, "state": state})
    return clean


def _sanitize_sudo_groups(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    clean, seen = [], set()
    for item in raw_list[:50]:
        if isinstance(item, str):
            grp, nopw = item.strip(), False
        elif isinstance(item, dict):
            grp = str(item.get("group") or "").strip()
            nopw = bool(item.get("nopasswd", False))
        else:
            continue
        if not grp or not SUDO_GROUP_RE.match(grp):
            continue
        gkey = grp.lower()
        if gkey in seen:
            continue
        seen.add(gkey)
        clean.append({"group": grp, "nopasswd": nopw})
    return clean


def _sanitize_printers(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    clean, seen = [], set()
    for item in raw_list[:40]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or not PRINTER_NAME_RE.match(name):
            continue
        state = str(item.get("state") or "present").strip().lower()
        if state not in ("present", "absent", "unset"):
            state = "present"
        uri = str(item.get("uri") or "").strip()
        if state == "present" and (not uri or not PRINTER_URI_RE.match(uri)):
            continue
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        clean.append({
            "name": name,
            "uri": uri,
            "location": str(item.get("location") or "").strip()[:80],
            "description": str(item.get("description") or "").strip()[:120],
            "default": bool(item.get("default", False)) if state == "present" else False,
            "state": state,
        })
    return clean


def save_gpo(payload_str: str) -> None:
    data = json.loads(payload_str)
    gpo_id = slugify(data.get("id") or data["name"])
    scope = "machine" if str(data.get("scope") or "user").lower() == "machine" else "user"
    clean_rules: dict = {}
    for k, v in (data.get("rules") or {}).items():
        if v is None:
            continue
        if k in ("sudo_groups", "sudo_groups_enabled", "printers", "printers_enabled") and scope != "machine":
            continue
        if k == "shared_resources":
            sr = _sanitize_shared_resources(v)
            if sr:
                clean_rules[k] = sr
        elif k == "logon_scripts":
            ls = _sanitize_logon_scripts(v)
            if ls:
                clean_rules[k] = ls
        elif k == "flatpak_apps":
            fp = _sanitize_flatpak_apps(v)
            if fp:
                clean_rules[k] = fp
        elif k == "sudo_groups":
            sg = _sanitize_sudo_groups(v)
            if sg:
                clean_rules[k] = sg
        elif k == "printers":
            pr = _sanitize_printers(v)
            if pr:
                clean_rules[k] = pr
        elif k == "folder_redirection_folders":
            if isinstance(v, list):
                valid_f = list(dict.fromkeys(
                    str(f).strip().upper() for f in v if str(f).strip().upper() in REDIRECTABLE_XDG_FOLDERS
                ))
                if valid_f:
                    clean_rules[k] = valid_f
        elif k == "folder_backup_folders":
            if isinstance(v, list):
                valid_b = list(dict.fromkeys(
                    str(f).strip().upper() for f in v if str(f).strip().upper() in REDIRECTABLE_XDG_FOLDERS
                ))
                if valid_b:
                    clean_rules[k] = valid_b
        elif k == "folder_redirection_share":
            sh_n = str(v or "").strip().lstrip(".")
            if sh_n and SHARE_FOLDER_NAME_RE.match(sh_n):
                clean_rules[k] = sh_n
        elif k in ("faillock_deny", "faillock_unlock_time", "screen_off_minutes", "screen_lock_timeout_minutes"):
            try:
                clean_rules[k] = max(0, min(86400, int(v)))
            except (TypeError, ValueError):
                pass
        elif k == "scheduled_shutdown_time":
            m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(v).strip())
            if m:
                clean_rules[k] = f"{int(m.group(1)):02d}:{m.group(2)}"
        elif isinstance(v, str):
            vc = v.strip()
            if vc:
                clean_rules[k] = vc
        else:
            clean_rules[k] = v

    obj = {
        "name": str(data.get("name") or gpo_id).strip(),
        "scope": scope,
        "rules": clean_rules,
    }
    write_json_atomic(os.path.join(POLICIES_DIR, f"{gpo_id}.json"), obj)
    audit_record("save_gpo", gpo_id, True, {"scope": obj["scope"]})
    print(json.dumps({"ok": True, "id": gpo_id}))


def delete_gpo(gpo_id: str) -> None:
    gid = slugify(gpo_id)
    path = os.path.join(POLICIES_DIR, f"{gid}.json")
    if os.path.exists(path):
        os.remove(path)
    links = [l for l in read_links() if l.get("gpo_id") != gid]
    write_json_atomic(LINKS_FILE, links)
    audit_record("delete_gpo", gid, True)
    print(json.dumps({"ok": True}))


def is_link_scope_compatible(scope: str, target_type: str) -> bool:
    """Return True if target_type can ever match a GPO of the given scope in gpo_engine._match_link."""
    sc = str(scope or "user").strip().lower()
    tt = str(target_type or "").strip().lower()
    if sc == "machine":
        return tt in ("ou", "group", "computer", "host", "machine")
    return tt in ("ou", "group", "user")


def add_link(payload_str: str) -> None:
    data = json.loads(payload_str)
    gpo_id = str(data["gpo_id"]).strip()
    target_type = str(data["target_type"]).strip().lower()
    gpo_map = {g["id"]: g for g in list_gpos()}
    gpo = gpo_map.get(gpo_id)
    if gpo and not is_link_scope_compatible(gpo.get("scope", "user"), target_type):
        print(json.dumps({
            "ok": False,
            "error": f"Incompatible scope: a '{gpo.get('scope')}' GPO cannot be linked to '{target_type}'.",
        }))
        return
    links = read_links()
    entry = {
        "id": f"lnk-{int(time.time() * 1000)}",
        "target_type": target_type,
        "target_id": str(data["target_id"]).strip().lower(),
        "target_label": str(data.get("target_label") or data["target_id"]).strip(),
        "gpo_id": gpo_id,
        "enabled": True,
    }
    links.append(entry)
    write_json_atomic(LINKS_FILE, links)
    audit_record("add_link", entry["gpo_id"], True, {"target_type": entry["target_type"], "target_id": entry["target_id"]})
    print(json.dumps({"ok": True}))


def evaluate_effective(payload_str: str) -> dict:
    """Dry-run effective GPO evaluation for a host (+ optional user) using server.api.gpo_engine."""
    from server.api.ad_directory import ADDirectory
    from server.api.gpo_engine import evaluate_from_sysvol

    data = json.loads(payload_str or "{}")
    host = re.sub(r"[^A-Za-z0-9._-]", "", str(data.get("host") or "").strip()).split(".", 1)[0]
    user = str(data.get("user") or "").strip()
    if not host:
        return {"ok": False, "error": "Select a computer to evaluate."}
    directory = ADDirectory(sam_ldb_path=SAM_LDB, domain=DOMAIN, cache_ttl=0.0)
    comp = directory.resolve_computer(host)
    u_prin = directory.resolve_user(user)
    res = evaluate_from_sysvol(
        sysvol_gpo_dir=BASE_DIR,
        host=host,
        user=user,
        computer=comp,
        user_principal=u_prin,
    )
    res["computer"] = {
        "name": comp.name,
        "dn": comp.dn,
        "ancestor_ous": list(comp.ancestor_ous),
        "groups": sorted(comp.groups),
        "enabled": comp.enabled,
    }
    res["user_principal"] = {
        "name": u_prin.name,
        "dn": u_prin.dn,
        "ancestor_ous": list(u_prin.ancestor_ous),
        "groups": sorted(u_prin.groups),
    }
    return res


def toggle_link(link_id: str) -> None:
    links = read_links()
    for l in links:
        if l.get("id") == link_id:
            l["enabled"] = not l.get("enabled", True)
    write_json_atomic(LINKS_FILE, links)
    audit_record("toggle_link", link_id, True)
    print(json.dumps({"ok": True}))


def remove_link(link_id: str) -> None:
    links = [l for l in read_links() if l.get("id") != link_id]
    write_json_atomic(LINKS_FILE, links)
    audit_record("remove_link", link_id, True)
    print(json.dumps({"ok": True}))


def wallpaper_data(name: str) -> dict:
    """Return a wallpaper from WALLPAPER_DIR as base64 for the Cockpit preview (library files only)."""
    raw = str(name or "").strip()
    if not raw or os.path.basename(raw) != raw or raw not in discover_wallpapers():
        return {"ok": False, "error": "Unknown wallpaper."}
    path = os.path.join(WALLPAPER_DIR, raw)
    size = os.path.getsize(path)
    if size > MAX_WALLPAPER_BYTES:
        return {"ok": False, "error": "Image exceeds 12 MB limit."}
    with open(path, "rb") as fh:
        blob = fh.read()
    ext = os.path.splitext(raw)[1].lower()
    mime = {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
    return {"ok": True, "filename": raw, "mime": mime, "size": size, "data_b64": base64.b64encode(blob).decode("ascii")}


def upload_wallpaper() -> None:
    try:
        data = json.loads(sys.stdin.read() or "{}")
        base = os.path.basename(str(data.get("filename") or "").strip())
        stem, ext = os.path.splitext(base)
        ext = ext.lower()
        if ext not in WALLPAPER_EXTS:
            print(json.dumps({"ok": False, "error": "Unsupported format. Use .jpg, .jpeg, .png, or .webp."}))
            return
        ascii_stem = "".join(ch for ch in unicodedata.normalize("NFKD", stem) if not unicodedata.combining(ch))
        clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_stem).strip(".-_") or f"wallpaper-{int(time.time())}"
        fname = f"{clean_stem[:64]}{ext}"
        blob = base64.b64decode(str(data.get("data_b64") or "").strip(), validate=True)
        if not blob or len(blob) > MAX_WALLPAPER_BYTES:
            print(json.dumps({"ok": False, "error": "Image empty or exceeds 12 MB limit."}))
            return
        valid_magic = (
            (ext in (".jpg", ".jpeg") and blob.startswith(b"\xff\xd8\xff"))
            or (ext == ".png" and blob.startswith(b"\x89PNG\r\n\x1a\n"))
            or (ext == ".webp" and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP")
        )
        if not valid_magic:
            print(json.dumps({"ok": False, "error": "File is not a valid JPG, PNG, or WebP image."}))
            return
        os.makedirs(WALLPAPER_DIR, mode=0o755, exist_ok=True)
        dest = os.path.join(WALLPAPER_DIR, fname)
        tmp = os.path.join(WALLPAPER_DIR, f".{fname}.{os.getpid()}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
        audit_record("upload_wallpaper", fname, True, {"size": len(blob)})
        print(json.dumps({"ok": True, "filename": fname, "wallpapers": discover_wallpapers()}))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))


def search_flatpak(raw_query: str = "", *, limit: int = 12, allow_remote: bool = True) -> dict:
    """Search Flatpak applications via Flathub API v2 with automatic offline catalog fallback (R-23)."""
    query = str(raw_query or "").strip()
    max_hits = max(1, min(25, int(limit or 12)))

    def _local_matches(q: str) -> list[dict]:
        ql = q.lower()
        if not ql:
            return BUILTIN_FLATPAK_CATALOG[:max_hits]
        return [
            item for item in BUILTIN_FLATPAK_CATALOG
            if ql in item["name"].lower() or ql in item["id"].lower() or ql in item["summary"].lower()
        ][:max_hits]

    if not query:
        return {"ok": True, "source": "catalog", "offline": False, "results": _local_matches("")}

    if allow_remote:
        try:
            body = json.dumps({"query": query, "hits_per_page": max_hits}).encode("utf-8")
            req = urllib.request.Request(
                FLATHUB_SEARCH_URL,
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": "linux-ad-gpo/2.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            results = []
            seen: set[str] = set()
            for hit in (payload.get("hits") or []):
                if not isinstance(hit, dict):
                    continue
                app_id = str(hit.get("app_id") or "").strip()
                if not app_id or not FLATPAK_ID_RE.match(app_id) or app_id.lower() in seen:
                    continue
                seen.add(app_id.lower())
                results.append({
                    "id": app_id,
                    "name": str(hit.get("name") or app_id).strip()[:80],
                    "summary": str(hit.get("summary") or "").strip()[:160],
                    "verified": bool(hit.get("verification_verified")),
                })
                if len(results) >= max_hits:
                    break
            return {"ok": True, "source": "flathub", "offline": False, "results": results}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            pass

    return {"ok": True, "source": "catalog", "offline": True, "results": _local_matches(query)}


def remove_inventory(host: str) -> None:
    safe = re.sub(r"[^A-Za-z0-9._-]", "", str(host or "").strip())
    if not safe:
        print(json.dumps({"ok": False, "error": "Invalid host name."}))
        return
    removed = False
    inv_root = Path(INVENTORY_DIR)
    if inv_root.is_dir():
        for entry in inv_root.glob("*.json"):
            if entry.stem.lower() == safe.lower():
                try:
                    entry.unlink()
                    removed = True
                except OSError:
                    pass
    audit_record("remove_inventory", safe.upper(), True, {"removed": removed})
    print(json.dumps({"ok": True, "removed": removed}))


def set_computer_enabled(host: str, enabled: bool) -> None:
    safe = re.sub(r"[^A-Za-z0-9._-]", "", str(host or "").strip()).rstrip("$")
    if not safe or safe.lower() == DC_HOSTNAME.lower():
        print(json.dumps({"ok": False, "error": "Invalid or protected host name."}))
        return
    base_dn = get_base_dn()
    for r in ldb_query(f"(&(objectClass=computer)(cn={safe}))", ["dn", "userAccountControl"], base_dn=base_dn):
        dn = (r.get("dn") or [""])[0].lower()
        try:
            uac = int((r.get("useraccountcontrol") or ["0"])[0])
        except ValueError:
            uac = 0
        if "ou=domain controllers" in dn or (uac & 0x2000):
            print(json.dumps({"ok": False, "error": "Domain Controllers cannot be disabled."}))
            return
    action_cmd = "enable" if enabled else "disable"
    res = subprocess.run(["samba-tool", "user", action_cmd, f"{safe}$"], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "samba-tool failed").strip()
        audit_record("set_computer_enabled", safe.upper(), False, {"enabled": enabled, "error": err})
        print(json.dumps({"ok": False, "error": err}))
        return
    audit_record("set_computer_enabled", safe.upper(), True, {"enabled": enabled})
    print(json.dumps({"ok": True, "host": safe.upper(), "enabled": enabled}))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    if cmd == "state":
        get_state()
    elif cmd == "save_gpo":
        save_gpo(sys.argv[2])
    elif cmd == "delete_gpo":
        delete_gpo(sys.argv[2])
    elif cmd == "add_link":
        add_link(sys.argv[2])
    elif cmd == "toggle_link":
        toggle_link(sys.argv[2])
    elif cmd == "remove_link":
        remove_link(sys.argv[2])
    elif cmd == "remove_inventory":
        remove_inventory(sys.argv[2])
    elif cmd == "disable_computer":
        set_computer_enabled(sys.argv[2], False)
    elif cmd == "enable_computer":
        set_computer_enabled(sys.argv[2], True)
    elif cmd == "seed_starter":
        seed_starter()
        print(json.dumps({"ok": True}))
    elif cmd == "upload_wallpaper":
        upload_wallpaper()
    elif cmd == "read_wallpaper":
        print(json.dumps(wallpaper_data(sys.argv[2] if len(sys.argv) > 2 else "")))
    elif cmd == "evaluate":
        print(json.dumps(evaluate_effective(sys.argv[2] if len(sys.argv) > 2 else "{}"), ensure_ascii=False))
    elif cmd == "search_flatpak":
        print(json.dumps(search_flatpak(sys.argv[2] if len(sys.argv) > 2 else ""), ensure_ascii=False))
    elif cmd == "enable_addon":
        print(json.dumps(set_addon_enabled(sys.argv[2] if len(sys.argv) > 2 else "", True), ensure_ascii=False))
    elif cmd == "disable_addon":
        print(json.dumps(set_addon_enabled(sys.argv[2] if len(sys.argv) > 2 else "", False), ensure_ascii=False))
    else:
        print(json.dumps({"ok": False, "error": f"Unknown command: {cmd}"}))
