# SPDX-License-Identifier: GPL-3.0-or-later
"""Zero-shell HTTPS compressed folder backup & restore client ("Roaming Light").

Keeps 100% of user files on local SSD (zero freezes on unstable Wi-Fi) and syncs
selected XDG folders as compressed ``.tar.gz`` archives via linux-ad-gpo-api HTTPS.
Enforces pull-before-push per machine so logging into a replacement workstation
always restores the user's files before uploads are permitted.
"""

from __future__ import annotations

import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import ssl
import tarfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".cache",
    ".local/share/Trash",
    "node_modules",
    "__pycache__",
    "*.iso",
    "*.tmp",
    "*.part",
    "*.swp",
)
SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _is_excluded(rel_posix: str, name: str, excludes: tuple[str, ...] | list[str]) -> bool:
    parts = rel_posix.split("/")
    for pat in excludes:
        p = str(pat or "").strip()
        if not p:
            continue
        if p in parts or rel_posix == p or rel_posix.startswith(p.rstrip("/") + "/"):
            return True
        if fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel_posix, p):
            return True
    return False


def pack_folder_targz(
    local_dir: str | Path,
    *,
    max_file_bytes: int = 50 * 1024 * 1024,
    excludes: tuple[str, ...] | list[str] = DEFAULT_EXCLUDES,
) -> tuple[bytes, int, str]:
    """Pack a local directory into an in-memory compressed ``.tar.gz`` with exclusions.

    Returns ``(archive_bytes, regular_file_count, sha256_hex)``.
    """
    base = Path(local_dir)
    buf = io.BytesIO()
    file_count = 0
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gzf:
        with tarfile.open(fileobj=gzf, mode="w") as tf:
            if base.is_dir():
                for root_str, dirnames, filenames in os.walk(base, followlinks=False):
                    root = Path(root_str)
                    rel_root = root.relative_to(base).as_posix()
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if not _is_excluded(d if rel_root == "." else f"{rel_root}/{d}", d, excludes)
                    )
                    for fname in sorted(filenames):
                        rel = fname if rel_root == "." else f"{rel_root}/{fname}"
                        if _is_excluded(rel, fname, excludes):
                            continue
                        fp = root / fname
                        if fp.is_symlink() or not fp.is_file():
                            continue
                        try:
                            st = fp.stat()
                            if max_file_bytes > 0 and st.st_size > max_file_bytes:
                                continue
                            tf.add(fp, arcname=rel, recursive=False)
                            file_count += 1
                        except OSError:
                            continue
    blob = buf.getvalue()
    return blob, file_count, hashlib.sha256(blob).hexdigest()


def safe_extract_targz(
    blob: bytes,
    target_dir: str | Path,
    *,
    uid: int | None = None,
    gid: int | None = None,
    preserve_newer: bool = True,
) -> int:
    """Safely extract a ``.tar.gz`` into ``target_dir`` (rejecting path traversal / ZipSlip).

    When ``preserve_newer=True``, never overwrites an existing local file whose mtime is newer
    than the archive entry.
    """
    dest = Path(target_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0 and uid is not None and gid is not None:
        try:
            os.chown(dest, uid, gid)
        except OSError:
            pass
    extracted = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        for member in tf.getmembers():
            rel = member.name.replace("\\", "/")
            if rel.startswith("/") or ".." in Path(rel).parts:
                raise ValueError(f"Unsafe archive entry: {member.name!r}")
            if member.issym() or member.islnk() or not (member.isreg() or member.isdir()):
                continue
            out_path = (dest / rel).resolve()
            if not (out_path == dest or dest in out_path.parents):
                raise ValueError(f"Archive entry escapes target dir: {member.name!r}")
            if member.isdir():
                out_path.mkdir(parents=True, exist_ok=True)
            else:
                if preserve_newer and out_path.is_file():
                    try:
                        if out_path.stat().st_mtime > float(member.mtime or 0):
                            continue
                    except OSError:
                        pass
                out_path.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    out_path.write_bytes(src.read())
                    os.chmod(out_path, (member.mode & 0o700) or 0o600)
                    if member.mtime:
                        try:
                            os.utime(out_path, (member.mtime, member.mtime))
                        except OSError:
                            pass
                    extracted += 1
            if os.geteuid() == 0 and uid is not None and gid is not None:
                try:
                    os.chown(out_path, uid, gid)
                except OSError:
                    pass
    return extracted


def _build_ssl_context(ca_cert: str | Path | None) -> ssl.SSLContext | None:
    if ca_cert and Path(ca_cert).is_file():
        return ssl.create_default_context(cafile=str(ca_cert))
    return None


def _load_stamp(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_stamp(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def sync_folder_backup_https(
    *,
    server_url: str,
    token: str,
    ca_cert: str | Path | None = None,
    username: str,
    folder_name: str,
    local_dir: str | Path,
    state_dir: str | Path,
    host: str = "",
    uid: int | None = None,
    gid: int | None = None,
    max_file_bytes: int = 50 * 1024 * 1024,
    excludes: tuple[str, ...] | list[str] = DEFAULT_EXCLUDES,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Pull-before-push compressed HTTPS backup sync for a single user folder."""
    if not SAFE_SEG_RE.match(username) or not SAFE_SEG_RE.match(folder_name):
        return {"ok": False, "error": "invalid_identifier"}

    url = f"{server_url.rstrip('/')}/api/v1/backup/{username}/{folder_name}"
    ssl_ctx = _build_ssl_context(ca_cert)
    headers = {"X-API-Token": token}
    if host:
        headers["X-Client-Host"] = host

    stamp_path = Path(state_dir) / f"backup-{username}-{folder_name}.json"
    stamp = _load_stamp(stamp_path)

    # 1. Pull-before-push on a fresh workstation (prevents empty PC wiping server backup!)
    if not stamp.get("restored"):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, context=ssl_ctx, timeout=timeout_sec) as resp:
                blob = resp.read()
                restored_files = safe_extract_targz(blob, local_dir, uid=uid, gid=gid)
                sha = hashlib.sha256(blob).hexdigest()
                _save_stamp(stamp_path, {"restored": True, "last_sha256": sha})
                return {"ok": True, "action": "restored", "files": restored_files, "sha256": sha}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                _save_stamp(stamp_path, {"restored": True, "last_sha256": ""})
                stamp = {"restored": True, "last_sha256": ""}
            else:
                return {"ok": False, "action": "pull_failed", "error": f"HTTP {exc.code}"}
        except Exception as exc:
            # Offline during first login: NEVER push an empty local folder!
            return {"ok": False, "action": "offline_skip_pull", "error": str(exc)}

    # 2. Pack & upload only if content changed
    blob, file_count, sha = pack_folder_targz(local_dir, max_file_bytes=max_file_bytes, excludes=excludes)
    if stamp.get("last_sha256") == sha:
        return {"ok": True, "action": "unchanged", "files": file_count, "sha256": sha}
    if file_count == 0 and stamp.get("last_sha256"):
        return {"ok": True, "action": "skipped_empty", "files": 0, "sha256": sha}

    put_headers = {**headers, "Content-Type": "application/gzip"}
    req = urllib.request.Request(url, data=blob, headers=put_headers, method="PUT")
    try:
        with urllib.request.urlopen(req, context=ssl_ctx, timeout=timeout_sec) as resp:
            _ = resp.read()
        _save_stamp(stamp_path, {"restored": True, "last_sha256": sha})
        return {"ok": True, "action": "uploaded", "files": file_count, "bytes": len(blob), "sha256": sha}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "action": "upload_failed", "error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "action": "offline_skip_upload", "error": str(exc)}
