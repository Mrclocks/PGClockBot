"""Static files of the panel: versioned assets are cached for a week and sent compressed once per file.

The middleware would compress a stylesheet of several hundred kilobytes again for every visitor; here the
compressed copy is kept in memory until the file changes.
"""

from __future__ import annotations

import asyncio
import gzip
from pathlib import Path
from typing import Any

from starlette.datastructures import Headers
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles

COMPRESSED_SUFFIXES = frozenset({".css", ".js", ".json", ".svg"})
COMPRESS_FROM_BYTES = 1024
# About the number of text assets the panel has; the oldest copy is dropped beyond it.
COPIES_KEPT = 256
WEEK = "public, max-age=604800, immutable"
# Asked again on every visit; an unchanged file is answered with 304.
REVALIDATE = "no-cache"
UNVERSIONED_SUFFIXES = frozenset({"", ".html", ".css", ".js", ".json"})

_copies: dict[tuple[str, int, int], bytes] = {}


def _compress(path: str) -> bytes:
    return gzip.compress(Path(path).read_bytes(), compresslevel=9, mtime=0)


async def _compressed(response: FileResponse) -> bytes | None:
    stat = response.stat_result
    if stat is None or stat.st_size < COMPRESS_FROM_BYTES:
        return None
    key = (str(response.path), stat.st_mtime_ns, stat.st_size)
    if key not in _copies:
        _copies[key] = await asyncio.to_thread(_compress, key[0])
        while len(_copies) > COPIES_KEPT:
            _copies.pop(next(iter(_copies)))
    return _copies[key]


class PanelStatic(StaticFiles):
    """``/static``: every page asks for its files with ``?v=``, so a new release has new addresses."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code != 200:
            return response
        response.headers.setdefault("Cache-Control", self.cache_control(path))
        request = Headers(scope=scope)
        if (
            scope["method"] != "GET" or "range" in request or "gzip" not in request.get("accept-encoding", "")
            or not isinstance(response, FileResponse) or Path(path).suffix not in COMPRESSED_SUFFIXES
        ):
            return response
        body = await _compressed(response)
        if body is None:
            return response
        kept = {name: value for name, value in response.headers.items() if name not in {"content-length", "accept-ranges"}}
        return Response(body, headers={**kept, "content-encoding": "gzip", "vary": "Accept-Encoding"})

    def cache_control(self, path: str) -> str:
        return WEEK


class GuideStatic(PanelStatic):
    """``/help``: its pages link their files without a version, so an update must show at the next visit."""

    def cache_control(self, path: str) -> str:
        return REVALIDATE if Path(path).suffix in UNVERSIONED_SUFFIXES else WEEK
