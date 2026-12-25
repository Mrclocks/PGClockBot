"""The web panel's users page: one sorted, filtered page of a shop's customers, counted in the database.

Sorting, filters and counts cover every customer of the shop, not a fetched slice. A search still
matches through the bounded search helpers and then sorts and pages its matches the same way.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.contact_search import phone_match_ids, phone_owner_clause
from app.services.customer_list import (
    FILTER_KEYS,
    WEB_DEFAULT_SORT,
    WEB_SORT_OPTIONS,
    CustomerFilter,
    customer_counts,
    customer_page,
    parse_sort,
)
from app.services.customer_marks import color_filter_clause
from app.services.list_query import filter_by_search
from app.services.user_search import SEARCH_LIMIT, clean_handle, with_search_matches
from app.services.users_ops import UserFilter, UserOpsRow, normalize_users_filter, ops_rows, scoped_users_where
from app.services.wallet import wallet_balances_for_scope

PAGE_SIZE = 50


@dataclass(frozen=True, slots=True)
class UsersPageQuery:
    shop_id: int | None
    search: str = ""
    filter_key: str = "all"
    color: str | None = None
    sort: str = WEB_DEFAULT_SORT
    page: int = 1
    focus_uid: int | None = None


@dataclass(slots=True)
class UsersPage:
    rows: list[UserOpsRow]
    counts: dict[str, int]
    filter_key: UserFilter
    sort: str
    page: int
    pages: int
    total: int
    focus_uid: int | None

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages


def parse_page(raw: object) -> int:
    """A 1-based page number from the address bar; anything else is the first page."""
    try:
        page = int(str(raw or "1").strip())
    except ValueError:
        return 1
    return page if 1 <= page <= 100_000 else 1


def parse_web_sort(raw: object) -> str:
    return parse_sort(raw, options=WEB_SORT_OPTIONS, default=WEB_DEFAULT_SORT)


async def _search_ids(
    session: AsyncSession, scope: ColumnElement[bool], search: str, *, shop_id: int | None
) -> list[int]:
    """Customers the search box finds: name, Telegram id, username, role, purse, status or verified phone."""
    recent = list(
        (await session.scalars(select(BotUser).where(scope).order_by(BotUser.id.desc()).limit(SEARCH_LIMIT))).all()
    )
    candidates = await with_search_matches(
        session, recent, scope, search, also=phone_owner_clause(search, shop_id=shop_id)
    )
    phone_ids = await phone_match_ids(session, search, shop_id=shop_id)
    wallets = await wallet_balances_for_scope(session, [int(u.id) for u in candidates], shop_id=shop_id)
    hits = filter_by_search(
        candidates,
        clean_handle(search),
        lambda u: (
            u.id,
            u.telegram_id,
            u.username,
            u.full_name,
            u.role,
            wallets.get(int(u.id), 0),
            "مسدود" if u.is_blocked else "فعال",
        ),
    )
    found = {int(u.id) for u in hits} | {int(uid) for uid in phone_ids}
    return [int(u.id) for u in candidates if int(u.id) in found]


async def _narrowing(session: AsyncSession, query: UsersPageQuery) -> ColumnElement[bool] | None:
    clauses: list[ColumnElement[bool]] = []
    if query.color:
        # This shop's own tags only (the platform's own on BotUser).
        clauses.append(color_filter_clause(query.shop_id, query.color))
    if query.search:
        scope = and_(scoped_users_where(query.shop_id), *clauses)
        clauses.append(BotUser.id.in_(await _search_ids(session, scope, query.search, shop_id=query.shop_id)))
    return and_(*clauses) if clauses else None


async def _pinned(
    session: AsyncSession, query: UsersPageQuery, narrow: ColumnElement[bool] | None, users: list[BotUser]
) -> tuple[list[BotUser], int | None]:
    """A deep-linked customer of this shop goes first on the first page, even outside the filter."""
    focus = query.focus_uid
    if not focus:
        return users, None
    clauses = [scoped_users_where(query.shop_id), BotUser.id == int(focus)]
    if narrow is not None:
        clauses.append(narrow)
    focused = await session.scalar(select(BotUser).where(*clauses))
    if focused is None:
        return users, None
    return [focused, *[u for u in users if int(u.id) != int(focus)]], int(focus)


async def load_users_page(session: AsyncSession, query: UsersPageQuery) -> UsersPage:
    """One page of the users list for ``query.shop_id`` (None = the platform), with its filter counts."""
    filter_key = normalize_users_filter(query.filter_key)
    sort = parse_web_sort(query.sort)
    narrow = await _narrowing(session, query)
    now = datetime.now(timezone.utc)
    # The counts hold the size of the chosen filter too, so the page does not count it a second time.
    counts = await customer_counts(session, shop_id=query.shop_id, narrow=narrow, now=now)
    page = await customer_page(
        session,
        shop_id=query.shop_id,
        sort=sort,
        page=query.page - 1,
        size=PAGE_SIZE,
        filters=CustomerFilter(ops=filter_key, narrow=narrow),
        now=now,
        total=counts[filter_key if filter_key in FILTER_KEYS else "total"],
    )
    users, focus = page.users, None
    if page.index == 0:
        users, focus = await _pinned(session, query, narrow, users)
    return UsersPage(
        rows=await ops_rows(session, users, shop_id=query.shop_id),
        counts=counts,
        filter_key=filter_key,
        sort=page.sort,
        page=page.index + 1,
        pages=page.count,
        total=page.total,
        focus_uid=focus,
    )


async def bulk_message_targets(
    session: AsyncSession, *, shop_id: int | None, filter_key: str, limit: int
) -> list[BotUser]:
    """Up to ``limit`` unblocked customers of this shop in ``filter_key``, the most urgent first."""
    blocked_out = BotUser.is_blocked.is_not(True)
    page = await customer_page(
        session,
        shop_id=shop_id,
        sort=WEB_DEFAULT_SORT,
        page=0,
        size=limit,
        filters=CustomerFilter(ops=normalize_users_filter(filter_key), narrow=blocked_out),
    )
    return page.users
