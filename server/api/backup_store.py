# SPDX-License-Identifier: GPL-3.0-or-later
"""Zero-shell compressed folder backup store for linux-ad-gpo-api.

Stores per-user, per-folder ``.tar.gz`` archives under ``<backup_root>/<user>/`` (0700)
with one rotated previous generation (``.prev.tar.gz``), atomic replacement, tar safety
validation (no absolute paths or ``..`` traversal), and anti-wipe protection that refuses
to overwrite a non-empty backup with an empty archive.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
from pathlib import Path
from typing import Any

USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
FOLDER_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
DEFAULT_MAX_ARCHIVE_BYTES = 100 * 1024 * 1024  # 100 MiB
DEFAULT_MAX_USER_BYTES = 200 * 1024 * 1024     # 200 MiB per user (all folders + .prev)
DEFAULT_MIN_FREE_BYTES = 2048 * 1024 * 1024    # 2 GiB free floor to protect Samba/AD


class StorageQuotaError(OSError):
    """Raised when saving a backup would breach per-user quota or minimum free disk space."""


def validate_segment(raw: str, pattern: re.Pattern[str], label: str) -> str:
    val = str(raw or "").strip()
    if not val or val in (".", "..") or ".." in val or not pattern.match(val):
        raise ValueError(f"invalid_{label}")
    return val


def inspect_targz(blob: bytes) -> int:
    """Validate gzip+tar archive structure, reject unsafe paths, and return regular file count."""
    if len(blob) < 2 or blob[:2] != b"\x1f\x8b":
        raise ValueError("invalid_gzip_header")
    file_count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            for member in tf.getmembers():
                name = member.name.replace("\\", "/")
                if name.startswith("/") or ".." in Path(name).parts:
                    raise ValueError("unsafe_archive_path")
                if member.issym() or member.islnk():
                    link = (member.linkname or "").replace("\\", "/")
                    if link.startswith("/") or ".." in Path(link).parts:
                        raise ValueError("unsafe_archive_link")
                if member.isreg():
                    file_count += 1
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"invalid_archive: {exc}") from exc
    return file_count


def _write_atomic_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


class BackupStore:
    def __init__(
        self,
        backup_root: str | Path = "/var/lib/linux-ad-gpo/backups",
        *,
        max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
        max_user_bytes: int = DEFAULT_MAX_USER_BYTES,
        min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
    ) -> None:
        self.root = Path(backup_root)
        self.max_archive_bytes = max(1024, int(max_archive_bytes))
        self.max_user_bytes = max(0, int(max_user_bytes))
        self.min_free_bytes = max(0, int(min_free_bytes))

    def _user_dir_other_bytes(self, udir: Path, exclude: set[Path]) -> int:
        if not udir.is_dir():
            return 0
        total = 0
        for entry in udir.iterdir():
            if entry in exclude or not entry.is_file():
                continue
            try:
                total += entry.stat().st_size
            except OSError:
                continue
        return total

    def _check_quotas(self, udir: Path, archive: Path, prev_archive: Path, meta_path: Path, new_size: int) -> None:
        if self.min_free_bytes > 0:
            probe = self.root if self.root.exists() else self.root.parent
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            try:
                free_bytes = shutil.disk_usage(probe).free
            except OSError:
                free_bytes = self.min_free_bytes + new_size
            if (free_bytes - new_size) < self.min_free_bytes:
                raise StorageQuotaError("disk_space_low")

        if self.max_user_bytes > 0:
            other_bytes = self._user_dir_other_bytes(udir, {archive, prev_archive, meta_path})
            rotated_bytes = 0
            if archive.is_file():
                try:
                    rotated_bytes = archive.stat().st_size
                except OSError:
                    rotated_bytes = 0
            if (other_bytes + rotated_bytes + new_size) > self.max_user_bytes:
                raise StorageQuotaError("user_quota_exceeded")

    def _paths(self, username: str, folder: str) -> tuple[Path, Path, Path, Path]:
        u = validate_segment(username, USER_RE, "username")
        f = validate_segment(folder, FOLDER_RE, "folder")
        udir = self.root / u
        return udir, udir / f"{f}.tar.gz", udir / f"{f}.prev.tar.gz", udir / f"{f}.meta.json"

    def get_meta(self, username: str, folder: str) -> dict[str, Any] | None:
        _, archive, _, meta_path = self._paths(username, folder)
        if not archive.is_file() or not meta_path.is_file():
            return None
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def read_backup(self, username: str, folder: str) -> tuple[bytes, dict[str, Any]] | None:
        _, archive, _, meta_path = self._paths(username, folder)
        if not archive.is_file():
            return None
        blob = archive.read_bytes()
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}
        meta.setdefault("sha256", hashlib.sha256(blob).hexdigest())
        meta.setdefault("size", len(blob))
        return blob, meta

    def save_backup(
        self,
        username: str,
        folder: str,
        blob: bytes,
        *,
        host: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """Validate and atomically store a folder backup with .prev rotation & anti-wipe guard."""
        if len(blob) > self.max_archive_bytes:
            raise ValueError("payload_too_large")
        file_count = inspect_targz(blob)
        udir, archive, prev_archive, meta_path = self._paths(username, folder)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        udir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(udir, 0o700)
        except OSError:
            pass

        prev_meta = self.get_meta(username, folder)
        if prev_meta and int(prev_meta.get("file_count", 0)) > 0 and file_count == 0 and not force:
            raise PermissionError("refusing_empty_overwrite")

        self._check_quotas(udir, archive, prev_archive, meta_path, len(blob))

        if archive.is_file():
            _write_atomic_bytes(prev_archive, archive.read_bytes(), mode=0o600)

        sha = hashlib.sha256(blob).hexdigest()
        meta = {
            "username": username,
            "folder": folder,
            "sha256": sha,
            "size": len(blob),
            "file_count": file_count,
            "host": str(host or "")[:64],
            "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _write_atomic_bytes(archive, blob, mode=0o600)
        _write_atomic_bytes(meta_path, (json.dumps(meta, indent=2) + "\n").encode("utf-8"), mode=0o600)
        return meta
