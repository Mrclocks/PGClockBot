"""Sort orders for PasarGuard user lists, applied by the panel across every user it holds.

The panel's ``/api/users`` takes a ``sort`` field, so a page is cut from the whole sorted list
rather than reordered after it was fetched. A panel too old to know the field refuses it (HTTP
422); the list is then read again unsorted, so it keeps working and only the order is lost.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode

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


def pg_users_href(page: int = 1, *, q: str = "", sort: str = DEFAULT_SORT) -> str:
    """A link into the web panel's PasarGuard user list; the default order and page are left out."""
    query: dict[str, str | int] = {}
    if q:
        query["q"] = q
    if parse_pg_user_sort(sort) != DEFAULT_SORT:
        query["sort"] = parse_pg_user_sort(sort)
    if page > 1:
        query["page"] = int(page)
    return f"{PG_USERS_PATH}?{urlencode(query)}" if query else PG_USERS_PATH


def column_sort_href(code: str, *, current: str, q: str = "") -> str:
    """A column header's link: its order from the first page, or the default order when it is already chosen,
    so a second click on a sorted column returns to the newest first."""
    target = DEFAULT_SORT if parse_pg_user_sort(current) == code else code
    return pg_users_href(q=q, sort=target)


def panel_sort_params(sort: str) -> dict[str, str]:
    return dict(_PANEL_PARAMS[parse_pg_user_sort(sort)])


async def get_sorted_users(pg: Any, params: dict[str, Any], sort: str) -> Any:
    """``pg.get_users`` in ``sort`` order; an older panel that refuses the order answers unsorted."""
    try:
        return await pg.get_users(**params, **panel_sort_params(sort))
    except PasarGuardError as exc:
        if not is_panel_rejection(exc):
            raise
        logger.info("panel refused the users sort; listing unsorted", exc_info=True)
        return await pg.get_users(**params)
