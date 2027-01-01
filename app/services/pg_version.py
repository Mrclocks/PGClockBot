"""Which major version the connected PasarGuard is, for the few requests whose meaning depends on it."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from app.services.pasarguard import PasarGuardError

logger = logging.getLogger(__name__)

# The panel is rarely upgraded while a form is open; the short read cache keeps the lookup cheap.
VERSION_MAX_AGE_SEC = 60.0
_MAJOR = re.compile(r"v?(\d{1,4})\.")


def major_version(stats: Any) -> int | None:
    """The major version in an answer of ``GET /api/system``; ``None`` when it names none."""
    version = stats.get("version") if isinstance(stats, dict) else None
    match = _MAJOR.match(version) if isinstance(version, str) else None
    return int(match.group(1)) if match else None


async def panel_is_at_least(client: Any, major: int) -> bool:
    """Whether the panel is ``major`` or newer; ``False`` when the account may not read it or nothing answers."""
    try:
        found = major_version(await client.get_system_stats(cache_max_age=VERSION_MAX_AGE_SEC))
    except (PasarGuardError, httpx.HTTPError):
        logger.info("PasarGuard version is not readable", exc_info=True)
        return False
    return found is not None and found >= major
