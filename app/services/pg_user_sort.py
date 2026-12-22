"""Sort orders for PasarGuard user lists, applied by the panel across every user it holds.

The panel's ``/api/users`` takes a ``sort`` field, so a page is cut from the whole sorted list
rather than reordered after it was fetched. A panel too old to know the field refuses it (HTTP
422); the list is then read again unsorted, so it keeps working and only the order is lost.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.customer_list import SortOption
from app.services.pasarguard import PasarGuardError, is_panel_rejection

logger = logging.getLogger(__name__)

SORT_NEWEST = "n"
SORT_EXPIRY = "e"
SORT_USAGE = "u"
SORT_NAME = "a"
DEFAULT_SORT = SORT_NEWEST

PG_USER_SORT_OPTIONS: tuple[SortOption, ...] = (
    SortOption(SORT_NEWEST, "جدیدترین"),
    SortOption(SORT_EXPIRY, "زودترین انقضا"),
    SortOption(SORT_USAGE, "بیشترین مصرف"),
    SortOption(SORT_NAME, "نام"),
)
# «زودترین انقضا» lists active users only: expired, limited and disabled users have nothing left to run out.
_PANEL_PARAMS: dict[str, dict[str, str]] = {
    SORT_NEWEST: {"sort": "-created_at"},
    SORT_EXPIRY: {"sort": "expire", "status": "active"},
    SORT_USAGE: {"sort": "-used_traffic"},
    SORT_NAME: {"sort": "username"},
}


def parse_pg_user_sort(raw: Any) -> str:
    """A known sort code, else the default: an old or tampered value never fails the list."""
    code = str(raw or "").strip()
    return code if code in _PANEL_PARAMS else DEFAULT_SORT


PG_USERS_PATH = "/pg/users"


def panel_sort_params(sort: str) -> dict[str, str]:
    return dict(_PANEL_PARAMS[parse_pg_user_sort(sort)])


async def get_sorted_users(pg: Any, params: dict[str, Any], sort: str) -> Any:
    """``pg.get_users`` in ``sort`` order; an older panel that refuses the order answers unsorted.

    What ``params`` asks for wins over what the order implies, such as the status of «زودترین انقضا».
    """
    try:
        return await pg.get_users(**{**panel_sort_params(sort), **params})
    except PasarGuardError as exc:
        if not is_panel_rejection(exc):
            raise
        logger.info("panel refused the users sort; listing unsorted", exc_info=True)
        return await pg.get_users(**params)
