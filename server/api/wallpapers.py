# SPDX-License-Identifier: GPL-3.0-or-later
"""Safe wallpaper serving and optional thumbnail generation."""

from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path

WALLPAPER_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._ -]+$")


class WallpaperStore:
    """Serves validated wallpaper files with optional cached JPEG thumbnails."""

    def __init__(self, wallpapers_dir: str | Path, thumb_cache_dir: str | Path) -> None:
        self.wallpapers_dir = Path(wallpapers_dir)
        self.thumb_cache_dir = Path(thumb_cache_dir)

    def resolve_safe_path(self, raw_filename: str) -> tuple[Path, str] | None:
        raw = str(raw_filename or "").strip()
        fname = os.path.basename(raw)
        if not fname or fname != raw or fname.startswith(".") or ".." in fname:
            return None
        if not SAFE_FILENAME_RE.match(fname):
            return None
        ext = os.path.splitext(fname)[1].lower()
        ctype = WALLPAPER_MIME.get(ext)
        if not ctype:
            return None
        fpath = self.wallpapers_dir / fname
        if not fpath.is_file() or fpath.is_symlink():
            return None
        return fpath, ctype

    def _build_thumbnail(self, fpath: Path) -> bytes | None:
        try:
            st = fpath.stat()
            self.thumb_cache_dir.mkdir(parents=True, exist_ok=True)
            safe_key = re.sub(r"[^A-Za-z0-9._-]", "_", fpath.name)
            tpath = self.thumb_cache_dir / f"{safe_key}_{int(st.st_mtime)}_{st.st_size}.jpg"
            if not tpath.is_file():
                made = False
                try:
                    from PIL import Image  # type: ignore[import-not-found]

                    with Image.open(fpath) as im:
                        im = im.convert("RGB")
                        im.thumbnail((360, 220))
                        tmp_t = tpath.with_name(f".{tpath.name}.{threading.get_ident()}.tmp")
                        im.save(tmp_t, format="JPEG", quality=78)
                        os.replace(tmp_t, tpath)
                        made = True
                except Exception:
                    pass
                if not made:
                    for tool in ("magick", "convert"):
                        tmp_t = tpath.with_name(f".{tpath.name}.{threading.get_ident()}.tmp.jpg")
                        res = subprocess.run(
                            [tool, str(fpath), "-resize", "360x220>", "-quality", "78", str(tmp_t)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                            check=False,
                        )
                        if res.returncode == 0 and tmp_t.is_file():
                            os.replace(tmp_t, tpath)
                            made = True
                            break
                        tmp_t.unlink(missing_ok=True)
            if tpath.is_file():
                return tpath.read_bytes()
        except Exception:
            return None
        return None

    def read_wallpaper(self, raw_filename: str, *, thumb: bool = False) -> tuple[bytes, str] | None:
        resolved = self.resolve_safe_path(raw_filename)
        if not resolved:
            return None
        fpath, ctype = resolved
        if thumb:
            thumb_blob = self._build_thumbnail(fpath)
            if thumb_blob is not None:
                return thumb_blob, "image/jpeg"
        return fpath.read_bytes(), ctype
