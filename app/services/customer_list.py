"""One page of a shop's customers, sorted across all of them in the database.

The bot and the web panel list customers through this module, so a sort means the same
everywhere and always covers every customer of the shop, never just the rows on one page.
Every order ends with the newest customer first, so rows never repeat or go missing between
pages. A shop (``shop_id``) sees only its own customers, wallets and services; ``None`` is the
platform's own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan, ShopWallet, UserService
from app.services.service_scope import shop_services_clause
from app.services.users_ops import scoped_users_where
from app.services.wallet import normalize_shop_id

SORT_NEWEST = "n"
SORT_WALLET = "w"
SORT_EXPIRY = "e"
SORT_NAME = "a"
DEFAULT_SORT = SORT_NEWEST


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
_SORT_CODES = frozenset(option.code for option in SORT_OPTIONS)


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


def parse_sort(raw: Any) -> str:
    """A known sort code, else the default: an old or tampered value never fails the list."""
    code = str(raw or "").strip()
    return code if code in _SORT_CODES else DEFAULT_SORT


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


def _name_key() -> ColumnElement[Any]:
    return func.lower(func.coalesce(func.nullif(func.trim(BotUser.full_name), ""), BotUser.username, ""))


def _ordered(query, sort: str, shop_id: int | None, now: datetime):
    newest = BotUser.id.desc()
    if sort == SORT_WALLET:
        balance, joins = _wallet_key(shop_id)
        for target, on in joins:
            query = query.outerjoin(target, on)
        return query.order_by(balance.desc(), newest)
    if sort == SORT_EXPIRY:
        upcoming = _next_expiry(shop_id, now)
        query = query.outerjoin(upcoming, upcoming.c.user_id == BotUser.id)
        return query.order_by(upcoming.c.next_expiry.asc().nulls_last(), newest)
    if sort == SORT_NAME:
        name = _name_key()
        # Customers without any name come last, not first.
        return query.order_by((name == "").asc(), name.asc(), newest)
    return query.order_by(newest)


async def customer_page(
    session: AsyncSession,
    *,
    shop_id: int | None,
    sort: str,
    page: int,
    size: int,
    now: datetime | None = None,
) -> CustomerPage:
    """Page ``page`` (0-based) of the shop's customers in ``sort`` order; a page past the end shows the last."""
    scope = normalize_shop_id(shop_id)
    sort = parse_sort(sort)
    where = scoped_users_where(scope)
    total = int(await session.scalar(select(func.count()).select_from(BotUser).where(where)) or 0)
    count = max(1, -(-total // size))
    index = min(max(0, int(page)), count - 1)
    query = _ordered(select(BotUser).where(where), sort, scope, now or datetime.now(timezone.utc))
    users = list((await session.scalars(query.offset(index * size).limit(size))).all())
    return CustomerPage(users=users, index=index, count=count, total=total, sort=sort)
