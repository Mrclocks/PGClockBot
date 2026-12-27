"""One page of a shop's customers, sorted across all of them in the database.

The bot and the web panel list customers through this module, so a sort means the same
everywhere and always covers every customer of the shop, never just the rows on one page.
Every order ends with the newest customer first, so rows never repeat or go missing between
pages. A shop (``shop_id``) sees only its own customers, wallets and services; ``None`` is the
platform's own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan, ShopWallet, UserService
from app.services.service_scope import shop_services_clause
from app.services.users_ops import DEFAULT_EXPIRE_DAYS, scoped_users_where
from app.services.wallet import normalize_shop_id

SORT_NEWEST = "n"
SORT_WALLET = "w"
SORT_EXPIRY = "e"
SORT_NAME = "a"
SORT_URGENT = "u"
SORT_SERVICES = "s"
SORT_VOLUME = "v"
DEFAULT_SORT = SORT_NEWEST
WEB_DEFAULT_SORT = SORT_URGENT


@dataclass(frozen=True, slots=True)
class SortOption:
    code: str
    label: str


# The order the choices are offered in; the codes are short because they ride in Telegram callbacks.
SORT_OPTIONS: tuple[SortOption, ...] = (
    SortOption(SORT_NEWEST, "جدیدترین"),
    SortOption(SORT_WALLET, "بیشترین موجودی"),
    SortOption(SORT_EXPIRY, "زودترین انقضا"),
    SortOption(SORT_NAME, "نام"),
)
# The web panel's list, in its order and words; the Mini App offers the same. It opens on the customers who need
# attention first.
WEB_SORT_OPTIONS: tuple[SortOption, ...] = (
    SortOption(SORT_URGENT, "نیازمند توجه"),
    SortOption(SORT_EXPIRY, "نزدیک‌ترین پایان"),
    SortOption(SORT_NEWEST, "جدیدترین"),
    SortOption(SORT_WALLET, "بیشترین موجودی"),
    SortOption(SORT_NAME, "نام"),
    SortOption(SORT_SERVICES, "بیشترین سرویس"),
    SortOption(SORT_VOLUME, "کمترین حجم"),
)
FILTER_KEYS: tuple[str, ...] = ("expiring", "low_volume", "no_service", "blocked", "alerts")
_DAY_SECONDS = 86400
_GB = 1024**3


@dataclass(frozen=True, slots=True)
class CustomerFilter:
    """Narrows the list: ``ops`` is a users-list filter key, ``narrow`` any extra condition (a tag, a search)."""

    ops: str = "all"
    narrow: ColumnElement[bool] | None = None


@dataclass(frozen=True, slots=True)
class CustomerPage:
    users: list[BotUser]
    index: int
    count: int
    total: int
    sort: str

    @property
    def is_split(self) -> bool:
        return self.count > 1


def parse_sort(raw: Any, *, options: Sequence[SortOption] = SORT_OPTIONS, default: str = DEFAULT_SORT) -> str:
    """A code among ``options``, else ``default``: an old or tampered value never fails the list."""
    code = str(raw or "").strip()
    return code if any(option.code == code for option in options) else default


def _wallet_key(shop_id: int | None) -> tuple[ColumnElement[Any], list[Any]]:
    """The balance to sort by and the join it needs: the shop's own purse, never another's."""
    if shop_id is None:
        return BotUser.wallet_balance, []
    balance = func.coalesce(ShopWallet.balance, 0)
    joined = and_(ShopWallet.user_id == BotUser.id, ShopWallet.reseller_id == int(shop_id))
    return balance, [(ShopWallet, joined)]


def _service_expiry() -> ColumnElement[Any]:
    """A service's expiry as the users list shows it: the panel's cached one, else plan days from purchase."""
    estimated = case(
        (Plan.duration_days > 0, UserService.created_at + func.make_interval(0, 0, 0, Plan.duration_days)),
        else_=None,
    )
    return case((UserService.quota_synced_at.is_not(None), UserService.quota_expire_at), else_=estimated)


def _next_expiry(shop_id: int | None, now: datetime):
    """Per customer, the soonest expiry still ahead among this shop's live services."""
    expiry = _service_expiry()
    return (
        select(UserService.bot_user_id.label("user_id"), func.min(expiry).label("next_expiry"))
        .select_from(UserService)
        .outerjoin(Plan, Plan.id == UserService.plan_id)
        .where(shop_services_clause(shop_id), UserService.is_cancelled.is_(False), expiry >= now)
        .group_by(UserService.bot_user_id)
        .subquery()
    )


def _service_volume() -> ColumnElement[Any]:
    """A service's volume in bytes as the users list shows it; NULL when it has no limit or no known one."""
    planned = case((Plan.data_limit_gb > 0, Plan.data_limit_gb * _GB), else_=None)
    synced = case((UserService.quota_data_limit_bytes > 0, UserService.quota_data_limit_bytes), else_=None)
    return case((UserService.quota_synced_at.is_not(None), synced), else_=planned)


def _service_totals(shop_id: int | None):
    """Per customer, how many services of this shop they have and the smallest volume among them."""
    return (
        select(
            UserService.bot_user_id.label("user_id"),
            func.count().label("services"),
            func.min(_service_volume()).label("smallest_volume"),
        )
        .select_from(UserService)
        .outerjoin(Plan, Plan.id == UserService.plan_id)
        .where(shop_services_clause(shop_id))
        .group_by(UserService.bot_user_id)
        .subquery()
    )


def _service_stats(shop_id: int | None, now: datetime):
    """Per customer, the alert flags and soonest expiry of the shop's services, as the users list computes them."""
    expiry = _service_expiry()
    window_end = now + timedelta(days=DEFAULT_EXPIRE_DAYS)
    return (
        select(
            UserService.bot_user_id.label("user_id"),
            func.bool_or(and_(expiry >= now, expiry <= window_end)).label("expiring"),
            func.bool_or(UserService.notified_traffic.is_(True)).label("low_volume"),
            func.bool_or(and_(UserService.notified_expire.is_(True), expiry <= window_end)).label("expire_notified"),
            func.min(expiry).label("soonest"),
        )
        .select_from(UserService)
        .outerjoin(Plan, Plan.id == UserService.plan_id)
        .where(shop_services_clause(shop_id))
        .group_by(UserService.bot_user_id)
        .subquery()
    )


def _filter_flags(stats) -> dict[str, ColumnElement[bool]]:
    expiring = func.coalesce(stats.c.expiring, False)
    low_volume = func.coalesce(stats.c.low_volume, False)
    return {
        "expiring": expiring,
        "low_volume": low_volume,
        "no_service": stats.c.user_id.is_(None),
        "blocked": BotUser.is_blocked.is_(True),
        "alerts": or_(expiring, low_volume, func.coalesce(stats.c.expire_notified, False)),
    }


def _urgency(stats, now: datetime) -> ColumnElement[Any]:
    """The users list's urgency score: blocked 5, expiring 40 plus up to 10 by days left, low volume 25,
    any alert 10; a customer without a service of this shop scores 0, as their row does."""
    flags = _filter_flags(stats)
    soonest = stats.c.soonest
    seconds_left = func.extract("epoch", soonest - now)
    days_left = case(
        (soonest <= now, 0), else_=func.greatest(1, func.ceil(seconds_left / _DAY_SECONDS))
    )
    points = [
        case((flags["blocked"], 5), else_=0),
        case((flags["expiring"], 40), else_=0),
        case((and_(flags["expiring"], soonest.is_not(None)), func.greatest(0, 10 - days_left)), else_=0),
        case((flags["low_volume"], 25), else_=0),
        case((flags["alerts"], 10), else_=0),
    ]
    total = points[0]
    for point in points[1:]:
        total = total + point
    return case((flags["no_service"], 0), else_=total)


def _name_key() -> ColumnElement[Any]:
    return func.lower(func.coalesce(func.nullif(func.trim(BotUser.full_name), ""), BotUser.username, ""))


def _ordered(query, sort: str, shop_id: int | None, now: datetime, stats):
    newest = BotUser.id.desc()
    if sort == SORT_URGENT:
        return query.order_by(_urgency(stats, now).desc(), newest)
    if sort == SORT_WALLET:
        balance, joins = _wallet_key(shop_id)
        for target, on in joins:
            query = query.outerjoin(target, on)
        return query.order_by(balance.desc(), newest)
    if sort == SORT_EXPIRY:
        upcoming = _next_expiry(shop_id, now)
        query = query.outerjoin(upcoming, upcoming.c.user_id == BotUser.id)
        return query.order_by(upcoming.c.next_expiry.asc().nulls_last(), newest)
    if sort in (SORT_SERVICES, SORT_VOLUME):
        totals = _service_totals(shop_id)
        query = query.outerjoin(totals, totals.c.user_id == BotUser.id)
        column = totals.c.services.desc() if sort == SORT_SERVICES else totals.c.smallest_volume.asc()
        return query.order_by(column.nulls_last(), newest)
    if sort == SORT_NAME:
        name = _name_key()
        # Customers without any name come last, not first.
        return query.order_by((name == "").asc(), name.asc(), newest)
    return query.order_by(newest)


def _filtered(query: Select, scope: int | None, filters: CustomerFilter, stats) -> Select:
    query = query.where(scoped_users_where(scope))
    if filters.narrow is not None:
        query = query.where(filters.narrow)
    if stats is not None:
        query = query.outerjoin(stats, stats.c.user_id == BotUser.id)
        flag = _filter_flags(stats).get(filters.ops)
        if flag is not None:
            query = query.where(flag)
    return query


async def _count(session: AsyncSession, scope: int | None, filters: CustomerFilter, now: datetime) -> int:
    # The sort does not change how many there are, so the services are only read for a filter that needs them.
    stats = _service_stats(scope, now) if filters.ops in FILTER_KEYS else None
    return int(await session.scalar(_filtered(select(func.count()).select_from(BotUser), scope, filters, stats)) or 0)


async def customer_page(
    session: AsyncSession,
    *,
    shop_id: int | None,
    sort: str,
    page: int,
    size: int,
    filters: CustomerFilter | None = None,
    now: datetime | None = None,
    total: int | None = None,
) -> CustomerPage:
    """Page ``page`` (0-based) of the shop's customers in ``sort`` order; a page past the end shows the last.

    ``total`` is how many customers ``filters`` holds when the caller has counted them already.
    """
    scope = normalize_shop_id(shop_id)
    sort = parse_sort(sort, options=WEB_SORT_OPTIONS)
    filters = filters or CustomerFilter()
    now = now or datetime.now(timezone.utc)
    needs_stats = sort == SORT_URGENT or filters.ops in FILTER_KEYS
    stats = _service_stats(scope, now) if needs_stats else None
    if total is None:
        total = await _count(session, scope, filters, now)
    count = max(1, -(-total // size))
    index = min(max(0, int(page)), count - 1)
    query = _ordered(_filtered(select(BotUser), scope, filters, stats), sort, scope, now, stats)
    users = list((await session.scalars(query.offset(index * size).limit(size))).all())
    return CustomerPage(users=users, index=index, count=count, total=total, sort=sort)


async def customer_counts(
    session: AsyncSession,
    *,
    shop_id: int | None,
    narrow: ColumnElement[bool] | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """How many of the shop's customers each users-list filter holds, counted in one query."""
    scope = normalize_shop_id(shop_id)
    stats = _service_stats(scope, now or datetime.now(timezone.utc))
    flags = _filter_flags(stats)
    columns = [func.count().label("total")] + [
        func.count().filter(flags[key]).label(key) for key in FILTER_KEYS
    ]
    query = _filtered(select(*columns).select_from(BotUser), scope, CustomerFilter(narrow=narrow), stats)
    row = (await session.execute(query)).one()
    return {key: int(value or 0) for key, value in row._mapping.items()}
