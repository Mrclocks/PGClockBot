"""The PasarGuard users whose time runs out within a few days, for the «رو به پایان» filter of the list.

The panel lists users by their end date but has no filter for it, so the list is read in that order until it passes the
last day that counts. Users without an end date come first or last, depending on the panel's database.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.formatting import parse_expire
from app.services.pasarguard import as_list

logger = logging.getLogger(__name__)

ENDING_DAYS = 7
SCAN_PAGE = 200
SCAN_PAGES = 10


def _end_of(user: dict[str, Any]) -> datetime | None:
    return parse_expire(user.get("expire") or user.get("expire_date"))


def _is_passed(ends: list[datetime | None], last_day: datetime, *, has_seen_end: bool) -> bool:
    """Whether nobody after this page can end by ``last_day``; never for a panel too old to order the list."""
    known = [end for end in ends if end is not None]
    if known != sorted(known):
        return False
    if known and known[-1] > last_day:
        return True
    return has_seen_end and ends[-1] is None


async def ending_users(ask: Callable[..., Awaitable[Any]]) -> list[dict[str, Any]]:
    """The users ``ask(offset=…, limit=…)`` lists by end date that end within ``ENDING_DAYS``, the soonest first."""
    last_day = datetime.now(timezone.utc) + timedelta(days=ENDING_DAYS)
    found: list[tuple[datetime, dict[str, Any]]] = []
    has_seen_end = False
    for number in range(SCAN_PAGES):
        rows = as_list(await ask(offset=number * SCAN_PAGE, limit=SCAN_PAGE), "users")
        ends = [_end_of(row) for row in rows]
        found += [(end, row) for end, row in zip(ends, rows, strict=True) if end is not None and end <= last_day]
        has_seen_end = has_seen_end or any(ends)
        if len(rows) < SCAN_PAGE or _is_passed(ends, last_day, has_seen_end=has_seen_end):
            break
    else:
        logger.warning("users that end soon: stopped after %s users", SCAN_PAGE * SCAN_PAGES)
    return [row for _end, row in sorted(found, key=lambda pair: pair[0])]
