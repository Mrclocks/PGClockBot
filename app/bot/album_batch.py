"""Treat the photos of one Telegram album as one step.

Telegram delivers each photo of an album as its own update, and the updates are handled in parallel.
A screen that refreshes after every message would then refresh once per photo, racing itself and
leaving duplicate screens, and staff would be alerted once per photo. The first photo of an album
becomes its leader: it waits a moment for the rest, then does the one refresh and the one alert;
the other photos only count themselves in. State is per process and expires, so a lost leader never
blocks a later album.
"""
from __future__ import annotations

import asyncio
import time

# How long the leader waits for the other photos of its album.
ALBUM_SETTLE_SECONDS = 1.5
# An album entry older than this belongs to a leader that did not finish; it is ignored.
ALBUM_ENTRY_TTL_SECONDS = 30.0

AlbumKey = tuple[int, int, str]
_albums: dict[AlbumKey, tuple[float, int]] = {}


def _drop_stale(now: float) -> None:
    for key in [key for key, (started, _count) in _albums.items() if now - started > ALBUM_ENTRY_TTL_SECONDS]:
        del _albums[key]


def join_album(key: AlbumKey) -> bool:
    """Count one photo of the album in; True for the first one, which leads the album."""
    now = time.monotonic()
    _drop_stale(now)
    entry = _albums.get(key)
    if entry is None:
        _albums[key] = (now, 1)
        return True
    _albums[key] = (entry[0], entry[1] + 1)
    return False


async def settle_album(key: AlbumKey) -> int:
    """Wait for the rest of the album and return how many photos it had (the leader's included)."""
    await asyncio.sleep(ALBUM_SETTLE_SECONDS)
    _started, count = _albums.pop(key, (0.0, 1))
    return count


def leave_album(key: AlbumKey) -> None:
    """Forget the album when its leader could not finish, so the next photo of it leads instead."""
    _albums.pop(key, None)
