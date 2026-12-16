# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract v1 extension lifecycle CLI (linux-ad-gpo-ext).

Provides neutral discovery, health probing, installation, and clean uninstallation
of external extensions registered under /etc/linux-ad-gpo/extensions.d/*.json.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .extensions import EXT_ID_RE

DEFAULT_EXTENSIONS_DIR = "/etc/linux-ad-gpo/extensions.d"
DEFAULT_CA_CERT = "/etc/linux-ad-gpo/pki/ca.pem"
DEFAULT_OPT_ROOT = "/opt"


def _is_safe_root_executable(path: Path, *, allowed_root: Path, require_root_owner: bool = True) -> bool:
    """Verify a candidate uninstall script is an executable regular file inside allowed_root."""
    try:
        resolved = path.resolve(strict=True)
        root_resolved = allowed_root.resolve(strict=True)
    except OSError:
        return False
    if resolved != root_resolved and root_resolved not in resolved.parents:
        return False
    try:
        st = resolved.stat()
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if not (st.st_mode & stat.S_IXUSR):
        return False
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return False
    if require_root_owner and st.st_uid != 0:
        return False
    return True


def resolve_uninstaller(
    ext_id: str,
    manifest: dict[str, Any],
    *,
    opt_root: str | Path = DEFAULT_OPT_ROOT,
    require_root_owner: bool = True,
) -> Path | None:
    """Resolve a safe uninstaller script path for a registered extension."""
    if not EXT_ID_RE.match(ext_id):
        return None
    ext_opt_dir = Path(opt_root) / ext_id
    if not ext_opt_dir.is_dir():
        return None

    candidates: list[Path] = []
    declared = str(manifest.get("uninstall_script") or "").strip()
    if declared:
        candidates.append(Path(declared))
    candidates.append(ext_opt_dir / "server" / "uninstall.sh")
    candidates.append(ext_opt_dir / "uninstall.sh")

    for cand in candidates:
        if _is_safe_root_executable(cand, allowed_root=ext_opt_dir, require_root_owner=require_root_owner):
            return cand.resolve()
    return None


def load_manifests(
    extensions_dir: str | Path = DEFAULT_EXTENSIONS_DIR,
    *,
    opt_root: str | Path = DEFAULT_OPT_ROOT,
    require_root_owner: bool = True,
) -> list[dict[str, Any]]:
    """Load all valid Contract v1 extension manifests with lifecycle metadata."""
    ext_dir = Path(extensions_dir)
    items: list[dict[str, Any]] = []
    if not ext_dir.is_dir():
        return items

    for path in sorted(ext_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        ext_id = str(data.get("id") or path.stem).strip().lower()
        name = str(data.get("name") or "").strip()
        version = str(data.get("version") or "").strip()
        contract_ver = str(data.get("contract_version") or "").strip()
        if not EXT_ID_RE.match(ext_id) or not name or not version or not contract_ver:
            continue
        presets = data.get("wizard_presets")
        uninstaller = resolve_uninstaller(ext_id, data, opt_root=opt_root, require_root_owner=require_root_owner)
        items.append({
            "id": ext_id,
            "name": name,
            "version": version,
            "contract_version": contract_ver,
            "description": str(data.get("description") or ""),
            "ui_url": str(data.get("ui_url") or ""),
            "health_url": str(data.get("health_url") or ""),
            "wizard_presets": len(presets) if isinstance(presets, list) else 0,
            "uninstall_script": str(uninstaller) if uninstaller else "",
            "manifest_path": str(path),
        })
    items.sort(key=lambda x: x["id"])
    return items


def probe_health(health_url: str, *, ca_cert: str | Path = DEFAULT_CA_CERT, timeout: float = 3.0) -> dict[str, Any]:
    """Probe an extension's declared health_url safely."""
    url = str(health_url or "").strip()
    if not url:
        return {"healthy": None, "status": None, "detail": "no health_url"}
    if not (url.startswith("https://") or url.startswith("http://")):
        return {"healthy": False, "status": None, "detail": "unsupported scheme"}

    ctx: ssl.SSLContext | None = None
    if url.startswith("https://"):
        ca_path = Path(ca_cert)
        if ca_path.is_file():
            ctx = ssl.create_default_context(cafile=str(ca_path))
        else:
            ctx = ssl.create_default_context()

    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            code = getattr(resp, "status", 200)
            return {"healthy": 200 <= code < 300, "status": code, "detail": "ok"}
    except urllib.error.HTTPError as exc:
        return {"healthy": False, "status": exc.code, "detail": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"healthy": False, "status": None, "detail": str(exc)}


def cmd_list(args: argparse.Namespace) -> int:
    items = load_manifests(args.extensions_dir, opt_root=args.opt_root)
    if args.json:
        print(json.dumps({"ok": True, "extensions": items}, indent=2, ensure_ascii=False))
        return 0
    if not items:
        print(f"No extensions registered in {args.extensions_dir}")
        return 0
    for ext in items:
        extra = []
        if ext["wizard_presets"]:
            extra.append(f"presets={ext['wizard_presets']}")
        if ext["uninstall_script"]:
            extra.append("uninstallable")
        suffix = f" ({', '.join(extra)})" if extra else ""
        print(f"{ext['id']:<20} v{ext['version']:<10} {ext['name']}{suffix}")
        if ext["ui_url"]:
            print(f"{'':20} UI: {ext['ui_url']}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    items = load_manifests(args.extensions_dir, opt_root=args.opt_root)
    if args.ext_id:
        target = args.ext_id.strip().lower()
        items = [e for e in items if e["id"] == target]
        if not items:
            msg = f"Extension '{target}' is not registered."
            if args.json:
                print(json.dumps({"ok": False, "error": msg}))
            else:
                sys.stderr.write(f"Error: {msg}\n")
            return 1

    results = []
    for ext in items:
        health = probe_health(ext["health_url"], ca_cert=args.ca_cert)
        results.append({**ext, "health": health})

    if args.json:
        print(json.dumps({"ok": True, "extensions": results}, indent=2, ensure_ascii=False))
        return 0
    if not results:
        print(f"No extensions registered in {args.extensions_dir}")
        return 0
    for ext in results:
        h = ext["health"]
        state = "HEALTHY" if h["healthy"] is True else ("UNKNOWN" if h["healthy"] is None else f"UNHEALTHY ({h['detail']})")
        print(f"{ext['id']:<20} v{ext['version']:<10} {state}")
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    if os.geteuid() != 0:
        sys.stderr.write("Error: 'install' must be run as root (use sudo).\n")
        return 1

    source = str(args.source or "").strip()
    extra = list(args.extra or [])
    if extra and extra[0] == "--":
        extra = extra[1:]

    tmp_dir: Path | None = None
    try:
        src_path = Path(source)
        if src_path.is_dir():
            work_dir = src_path.resolve()
        elif source.startswith(("https://", "http://", "git@")):
            if not shutil.which("git"):
                sys.stderr.write("Error: 'git' is required to install from a repository URL.\n")
                return 1
            tmp_dir = Path(tempfile.mkdtemp(prefix="linux_ad_gpo_ext_"))
            res = subprocess.run(["git", "clone", "--depth", "1", source, str(tmp_dir / "repo")], check=False)
            if res.returncode != 0:
                sys.stderr.write(f"Error: git clone failed for '{source}'.\n")
                return res.returncode
            work_dir = tmp_dir / "repo"
        else:
            sys.stderr.write(f"Error: source '{source}' is neither an existing directory nor a supported Git URL.\n")
            return 2

        installer = work_dir / "server" / "install.sh"
        if not installer.is_file():
            installer = work_dir / "install.sh"
        if not installer.is_file():
            sys.stderr.write(f"Error: no server/install.sh or install.sh found in '{work_dir}'.\n")
            return 2

        proc = subprocess.run(["bash", str(installer), *extra], cwd=str(work_dir), check=False)
        return proc.returncode
    finally:
        if tmp_dir and tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


def cmd_uninstall(args: argparse.Namespace) -> int:
    if os.geteuid() != 0:
        sys.stderr.write("Error: 'uninstall' must be run as root (use sudo).\n")
        return 1

    ext_id = str(args.ext_id or "").strip().lower()
    if not EXT_ID_RE.match(ext_id):
        sys.stderr.write(f"Error: invalid extension id '{ext_id}'.\n")
        return 2

    items = {e["id"]: e for e in load_manifests(args.extensions_dir, opt_root=args.opt_root)}
    ext = items.get(ext_id)
    if not ext:
        sys.stderr.write(f"Error: extension '{ext_id}' is not registered in {args.extensions_dir}.\n")
        return 1

    uninstaller = ext.get("uninstall_script") or ""
    if uninstaller:
        cmd = ["bash", uninstaller]
        if args.yes:
            cmd.append("--yes")
        if args.purge:
            cmd.append("--purge")
        extra = list(args.extra or [])
        if extra and extra[0] == "--":
            extra = extra[1:]
        cmd.extend(extra)
        proc = subprocess.run(cmd, check=False)
        return proc.returncode

    if args.force_unregister:
        Path(ext["manifest_path"]).unlink(missing_ok=True)
        print(f"Removed manifest {ext['manifest_path']} (no uninstaller script found).")
        return 0

    sys.stderr.write(
        f"Error: extension '{ext_id}' has no root-owned uninstaller under {args.opt_root}/{ext_id}/.\n"
        f"Run its vendor uninstaller manually, or pass --force-unregister to only remove its manifest.\n"
    )
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="linux-ad-gpo-ext",
        description="Manage Contract v1 external extensions registered under /etc/linux-ad-gpo/extensions.d/.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  linux-ad-gpo-ext list\n"
            "  linux-ad-gpo-ext status\n"
            "  sudo linux-ad-gpo-ext install /path/to/extension-repo\n"
            "  sudo linux-ad-gpo-ext install https://github.com/org/ext.git -- --yes\n"
            "  sudo linux-ad-gpo-ext uninstall <ext-id> --yes\n\n"
            "See also: man linux-ad-gpo(8)"
        ),
    )
    parser.add_argument(
        "--extensions-dir",
        default=os.environ.get("LINUX_AD_GPO_EXTENSIONS_DIR", DEFAULT_EXTENSIONS_DIR),
        help="Path to extensions.d directory",
    )
    parser.add_argument(
        "--opt-root",
        default=os.environ.get("LINUX_AD_GPO_OPT_ROOT", DEFAULT_OPT_ROOT),
        help="Root directory for installed extensions (default: /opt)",
    )
    parser.add_argument(
        "--ca-cert",
        default=os.environ.get("LINUX_AD_GPO_CA_CERT", DEFAULT_CA_CERT),
        help="Domain CA certificate for HTTPS health checks",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List registered Contract v1 extensions")
    p_list.add_argument("--json", action="store_true", help="Output JSON")
    p_list.set_defaults(func=cmd_list)

    p_status = sub.add_parser("status", help="Check extension status and health_url")
    p_status.add_argument("ext_id", nargs="?", default="", help="Optional extension id")
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_status.set_defaults(func=cmd_status)

    p_inst = sub.add_parser("install", help="Install an extension from a local directory or Git URL")
    p_inst.add_argument("source", help="Local directory or Git URL containing server/install.sh")
    p_inst.add_argument("extra", nargs=argparse.REMAINDER, help="Optional extra flags forwarded to install.sh")
    p_inst.set_defaults(func=cmd_install)

    p_uninst = sub.add_parser("uninstall", help="Uninstall a registered extension cleanly")
    p_uninst.add_argument("ext_id", help="Registered extension id")
    p_uninst.add_argument("--yes", "-y", action="store_true", help="Non-interactive confirmation")
    p_uninst.add_argument("--purge", action="store_true", help="Forward --purge to extension uninstaller")
    p_uninst.add_argument("--force-unregister", action="store_true", help="Remove manifest only if no uninstaller exists")
    p_uninst.add_argument("extra", nargs=argparse.REMAINDER, help="Optional extra flags forwarded to uninstall.sh")
    p_uninst.set_defaults(func=cmd_uninstall)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
