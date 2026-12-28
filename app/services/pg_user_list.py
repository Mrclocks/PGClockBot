"""One page of the web panel's PasarGuard user list: search, filters and order, applied by the panel itself.

The panel cuts the page from every user the account may see, so a filter never misses a user that is not on the
first page. Ownership is checked again on what comes back.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlencode

from app.services.formatting import PG_USER_STATUS_FA, pg_expire_fields
from app.services.list_query import (
    DEFAULT_LIST_PAGE_SIZE,
    build_list_pager,
    extract_list_total,
    list_offset,
    normalize_search_q,
)
from app.services.pasarguard import as_list, user_group_ids, user_subscription_url
from app.services.pg_user_edit import days_prefill, renewal_refusal, volume_prefill
from app.services.pg_user_ending import ending_users
from app.services.pg_user_scope import filter_pg_users_for_staff, is_full_pg_owner
from app.services.pg_user_sort import DEFAULT_SORT, PG_USERS_PATH, SORT_EXPIRY, get_sorted_users, parse_pg_user_sort

# The panel's own statuses, in the order they are shown.
STATUS_TABS: tuple[str, ...] = ("active", "on_hold", "limited", "expired", "disabled")
# The list also offers the active users whose time runs out within ``ENDING_DAYS``, which is no status of the panel.
ENDING = "ending"
LIST_FILTERS: dict[str, str] = {
    "active": PG_USER_STATUS_FA["active"], ENDING: "رو به پایان", **{key: PG_USER_STATUS_FA[key] for key in STATUS_TABS[1:]},
}
ADMIN_NAME_MAX = 128
MAX_GROUP_ID = 2**31 - 1
IdsByName = Callable[[str], Awaitable[list[int]]]


@dataclass(frozen=True, slots=True)
class PgUserQuery:
    """What the list shows, as read from the address; an unknown value is dropped, never an error."""

    q: str = ""
    status: str = ""
    group: int | None = None
    admin: str = ""
    sort: str = DEFAULT_SORT

    def href(self, page: int = 1, **changes: Any) -> str:
        """The list with these choices, or with ``changes`` in place of some of them."""
        chosen = {"q": self.q, "status": self.status, "group": self.group, "admin": self.admin, "sort": self.sort}
        chosen.update(changes)
        if parse_pg_user_sort(chosen["sort"]) == DEFAULT_SORT:
            chosen["sort"] = ""
        query = {name: value for name, value in chosen.items() if value}
        if page > 1:
            query["page"] = page
        return f"{PG_USERS_PATH}?{urlencode(query)}" if query else PG_USERS_PATH

    def sort_href(self, code: str) -> str:
        """A column header's link: its order from the first page, or the newest first when it is already chosen."""
        return self.href(sort=DEFAULT_SORT if self.sort == code else code)

    @property
    def is_narrowed(self) -> bool:
        return bool(self.group or self.admin)


@dataclass(frozen=True, slots=True)
class PgUserPage:
    users: list[dict[str, Any]]
    pager: dict[str, Any]


def may_filter_by_admin(staff: Mapping[str, Any]) -> bool:
    """Only the PasarGuard owner lists users of more than one admin."""
    return is_full_pg_owner(staff)


def parse_pg_user_query(params: Mapping[str, str], staff: Mapping[str, Any]) -> PgUserQuery:
    status = str(params.get("status") or "").strip()
    group = str(params.get("group") or "").strip()
    group_id = int(group) if group.isascii() and group.isdecimal() and len(group) <= 10 else 0
    admin = str(params.get("admin") or "").strip()[:ADMIN_NAME_MAX]
    return PgUserQuery(
        q=str(params.get("q") or "").strip(),
        status=status if status in LIST_FILTERS else "",
        group=group_id if 0 < group_id <= MAX_GROUP_ID else None,
        admin=admin if may_filter_by_admin(staff) else "",
        sort=parse_pg_user_sort(params.get("sort")),
    )


def status_tabs(query: PgUserQuery) -> list[dict[str, Any]]:
    """The «همه / فعال / …» tabs with their links; the other choices stay as they are."""
    choices = [("", "همه"), *LIST_FILTERS.items()]
    return [{"label": label, "href": query.href(status=key), "active": key == query.status} for key, label in choices]


def _panel_params(staff: Mapping[str, Any], query: PgUserQuery) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if query.status:
        params["status"] = "active" if query.status == ENDING else query.status
    if query.group:
        params["group"] = query.group
    if query.admin:
        params["admin"] = query.admin
    own_name = str(staff.get("pg_admin_username") or "").strip()
    if own_name and not is_full_pg_owner(staff):
        params["admin"] = own_name
    return params


def _with_row_fields(user: dict[str, Any]) -> dict[str, Any]:
    """What a row and its edit form show, next to what the panel sent."""
    expiry = pg_expire_fields(user)
    return {
        **user,
        "_sub_url": user_subscription_url(user),
        "_days_left": expiry["days_left"],
        "_expire_text": expiry["expire_text"],
        "_edit_gb": volume_prefill(user),
        "_edit_days": days_prefill(user),
        "_group_ids": user_group_ids(user),
        "_can_renew": not renewal_refusal(user),
    }


def _found_any(data: Any) -> bool:
    """Whether the search matched somebody, also when the page asked for lies past the last one."""
    return bool(as_list(data, "users") or (isinstance(data, dict) and extract_list_total(data)))


async def _search(pg: Any, params: dict[str, Any], query: PgUserQuery, ids_by_name: IdsByName | None) -> Any:
    """The panel searches username and note; what nobody has in either is also tried as a user id and a customer's name."""
    text = normalize_search_q(query.q)
    if not text:
        return await get_sorted_users(pg, params, query.sort)
    data = await get_sorted_users(pg, {**params, "search": text}, query.sort)
    if _found_any(data):
        return data
    if text.isascii() and text.isdecimal() and len(text) < 10:
        data = await get_sorted_users(pg, {**params, "ids": [int(text)]}, query.sort)
    if not _found_any(data) and ids_by_name is not None and (ids := await ids_by_name(text)):
        data = await get_sorted_users(pg, {**params, "ids": ids}, query.sort)
    return data


async def read_user_page(
    pg: Any, staff: Mapping[str, Any], query: PgUserQuery, page: int, *, ids_by_name: IdsByName | None = None
) -> PgUserPage:
    """One page of the list; ``ids_by_name`` finds the panel users of the customers a searched name belongs to."""
    if query.status == ENDING:
        return await _read_ending_page(pg, staff, query, page, ids_by_name)
    size = DEFAULT_LIST_PAGE_SIZE
    params = {"offset": list_offset(page, size), "limit": size, **_panel_params(staff, query)}
    data = await _search(pg, params, query, ids_by_name)
    fetched = as_list(data, "users")
    users = filter_pg_users_for_staff(fetched, staff)
    pager = build_list_pager(
        page=page, page_size=size, fetched=len(fetched),
        total=extract_list_total(data) if isinstance(data, dict) else None, scoped_len=len(users),
    )
    return PgUserPage(users=[_with_row_fields(user) for user in users], pager=pager)


async def _read_ending_page(
    pg: Any, staff: Mapping[str, Any], query: PgUserQuery, page: int, ids_by_name: IdsByName | None
) -> PgUserPage:
    """One page of the users that end soon, the soonest first; the panel orders them but cannot cut them by date."""
    by_end, chosen, size = replace(query, sort=SORT_EXPIRY), _panel_params(staff, query), DEFAULT_LIST_PAGE_SIZE

    async def ask(**window: int) -> Any:
        return await _search(pg, {**window, **chosen}, by_end, ids_by_name)

    users = filter_pg_users_for_staff(await ending_users(ask), staff)
    pager = build_list_pager(page=page, page_size=size, fetched=len(users), total=len(users))
    start = list_offset(pager["page"], size)
    return PgUserPage(users=[_with_row_fields(user) for user in users[start:start + size]], pager=pager)


def empty_user_page(page: int) -> PgUserPage:
    pager = build_list_pager(page=page, page_size=DEFAULT_LIST_PAGE_SIZE, fetched=0, total=None)
    return PgUserPage(users=[], pager=pager)
