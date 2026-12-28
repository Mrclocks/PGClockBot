"""One page of «نمایندگان» in the web panel: search, filters and order over every representative.

Users and traffic are live numbers only the panel has, so for these two orders the database returns the
filtered ids alone and they are ordered by what the caller read; full rows are loaded for one page.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Select, String, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, OrgPrincipal, ResellerProfile
from app.services.color_tags import normalize_color_filter
from app.services.customer_marks import color_filter_clause
from app.services.list_query import fold_search_text, ilike_pattern, normalize_search_q
from app.services.org_principals import DEPTH_TWO
from app.services.user_search import bot_user_search_clause, clean_handle, folded_column
from app.services.users_page import parse_page

PAGE_SIZE = 50

SORT_NEWEST = "n"
SORT_NAME = "a"
SORT_USERS = "u"
SORT_TRAFFIC = "t"
_SORTS = frozenset({SORT_NEWEST, SORT_NAME, SORT_USERS, SORT_TRAFFIC})
# Which live number of ``AdminFigures`` a sort orders by.
_LIVE_SORTS = {SORT_USERS: 0, SORT_TRAFFIC: 1}

LEVEL_ONE = "1"
LEVEL_TWO = "2"
STATE_OVERSOLD = "oversold"

# (users, used bytes) of a panel admin, by lower-case username.
AdminFigures = Mapping[str, tuple[int, int]]


@dataclass(frozen=True, slots=True)
class ListFilter:
    """What the page address asks for; an unknown value is ignored, never an error."""

    search: str = ""
    color: str | None = None
    level: str | None = None
    state: str | None = None
    sort: str = SORT_NEWEST
    page: int = 1

    @property
    def is_narrowed(self) -> bool:
        return bool(self.color or self.level or self.state)

    @property
    def needs_figures(self) -> bool:
        return self.sort in _LIVE_SORTS


@dataclass(frozen=True, slots=True)
class RepresentativePage:
    rows: list[tuple[BotUser, ResellerProfile]]
    total: int
    page: int
    pages: int
    sort: str

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages


def parse_filter(params: Mapping[str, str]) -> ListFilter:
    level, state, sort = params.get("level"), params.get("state"), params.get("sort")
    return ListFilter(
        search=normalize_search_q(params.get("q")),
        color=normalize_color_filter(params.get("color")),
        level=level if level in (LEVEL_ONE, LEVEL_TWO) else None,
        state=state if state == STATE_OVERSOLD else None,
        sort=sort if sort in _SORTS else SORT_NEWEST,
        page=parse_page(params.get("page")),
    )


def _is_child() -> ColumnElement[bool]:
    return exists(
        select(OrgPrincipal.id).where(
            OrgPrincipal.reseller_profile_id == ResellerProfile.id, OrgPrincipal.depth == DEPTH_TWO
        )
    )


def reseller_search_clause(raw: str) -> ColumnElement[bool] | None:
    person = bot_user_search_clause(raw)
    if person is None:
        return None
    pattern = ilike_pattern(fold_search_text(clean_handle(raw)))
    shop_names = (ResellerProfile.web_username, ResellerProfile.bot_username, ResellerProfile.pg_admin_username)
    return or_(person, *(folded_column(column).like(pattern, escape="\\") for column in shop_names))


def _conditions(wanted: ListFilter, oversold: Collection[int]) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if (search := reseller_search_clause(wanted.search)) is not None:
        conditions.append(search)
    if wanted.color:
        conditions.append(color_filter_clause(None, wanted.color))
    if wanted.level:
        conditions.append(_is_child() if wanted.level == LEVEL_TWO else ~_is_child())
    if wanted.state == STATE_OVERSOLD:
        conditions.append(ResellerProfile.user_id.in_(list(oversold)))
    return conditions


def _joined(query: Select[Any], conditions: Sequence[ColumnElement[bool]]) -> Select[Any]:
    return query.join(ResellerProfile, ResellerProfile.user_id == BotUser.id).where(*conditions)


def _name() -> ColumnElement[str]:
    # A person without a name or username is listed by the Telegram id, as the row shows it.
    return func.lower(func.coalesce(
        func.nullif(func.trim(BotUser.full_name), ""), func.nullif(BotUser.username, ""),
        cast(BotUser.telegram_id, String),
    ))


async def _ids_by_figure(
    session: AsyncSession, conditions: Sequence[ColumnElement[bool]], figures: AdminFigures, index: int
) -> list[int]:
    """Every matching profile id, the largest live number first; one the panel does not know comes last."""
    names = select(ResellerProfile.id, func.lower(func.trim(ResellerProfile.pg_admin_username))).select_from(BotUser)
    found = (await session.execute(_joined(names, conditions))).all()

    def rank(row: Any) -> tuple[int, int]:
        known = figures.get(str(row[1] or ""))
        return (known[index] if known else -1, int(row[0]))

    return [int(row[0]) for row in sorted(found, key=rank, reverse=True)]


async def representative_page(
    session: AsyncSession, wanted: ListFilter, *, figures: AdminFigures, oversold: Collection[int] = (),
    size: int = PAGE_SIZE,
) -> RepresentativePage:
    """The rows of one page and how many match; a page past the end shows the last one.

    Without live numbers (the panel is silent) the two live orders fall back to the newest first.
    """
    conditions = _conditions(wanted, oversold)
    total = int(await session.scalar(_joined(select(func.count()).select_from(BotUser), conditions)) or 0)
    pages = max(1, -(-total // size))
    page = min(wanted.page, pages)
    start = (page - 1) * size
    sort = SORT_NEWEST if wanted.sort in _LIVE_SORTS and not figures else wanted.sort
    query = _joined(select(BotUser, ResellerProfile), conditions)
    if sort in _LIVE_SORTS:
        ids = (await _ids_by_figure(session, conditions, figures, _LIVE_SORTS[sort]))[start:start + size]
        by_id = {
            int(profile.id): (user, profile)
            for user, profile in await session.execute(query.where(ResellerProfile.id.in_(ids)))
        }
        rows = [by_id[profile_id] for profile_id in ids if profile_id in by_id]
    else:
        newest = ResellerProfile.id.desc()
        order = (_name().asc(), newest) if sort == SORT_NAME else (newest,)
        found = await session.execute(query.order_by(*order).offset(start).limit(size))
        rows = [(user, profile) for user, profile in found]
    return RepresentativePage(rows=rows, total=total, page=page, pages=pages, sort=sort)
