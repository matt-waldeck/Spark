"""Lazy image cache: card art is downloaded on first view and served from disk after that."""
import asyncio
import os
import re
import shutil

import httpx
from fastapi import HTTPException

from . import __version__
from .config import CACHE_DIR

IMG_DIR = CACHE_DIR / "cards"
MAX_BYTES = 8 * 1024 * 1024
_EXT = {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif"}
_sem = asyncio.Semaphore(6)
_locks: dict[str, asyncio.Lock] = {}


def http_client_factory() -> httpx.AsyncClient:  # patched in tests
    return httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": f"Spark/{__version__}"})


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", s)[:100] or "_"


def cached_path(game: str, set_id: str | None, source_id: str, size: str, url: str):
    ext = url.rsplit(".", 1)[-1].lower()
    ext = ext if ext in _EXT else "img"
    return IMG_DIR / _safe(game) / _safe(set_id or "misc") / f"{_safe(source_id)}_{size}.{ext}"


def media_type(path) -> str:
    return _EXT.get(str(path).rsplit(".", 1)[-1].lower(), "application/octet-stream")


async def fetch(url: str, path) -> None:
    lock = _locks.setdefault(str(path), asyncio.Lock())
    async with lock:
        if path.exists():
            return
        async with _sem:
            try:
                async with http_client_factory() as c:
                    r = await c.get(url)
            except httpx.HTTPError as e:
                raise HTTPException(502, f"Image source unreachable: {type(e).__name__}") from e
        if r.status_code == 404:
            raise HTTPException(404, "No image available")
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
            raise HTTPException(502, "Image source returned an unexpected response")
        if len(r.content) > MAX_BYTES:
            raise HTTPException(502, "Image too large")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(r.content)
        os.replace(tmp, path)  # atomic: never serve half-written files
    _locks.pop(str(path), None)


def cache_stats() -> tuple[int, int]:
    files = size = 0
    for root, _, names in os.walk(IMG_DIR):
        for n in names:
            if n.endswith(".part"):
                continue
            files += 1
            size += os.path.getsize(os.path.join(root, n))
    return files, size


def clear_cache() -> None:
    shutil.rmtree(IMG_DIR, ignore_errors=True)
