"""One page of the platform's resellers, sorted across all of them in the database.

The admin bot's resellers list reads through this module. Every order ends with the newest
reseller first, so rows never repeat or go missing between pages. The numbers shown beside each
reseller (customers, sales of the last 30 days) are the ones it is sorted by.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, func, select, true, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, BotUserShop, Order, OrderStatus, ResellerProfile, Role
from app.services.customer_list import SortOption
from app.services.representative_list import reseller_search_clause

SORT_NEWEST = "n"
SORT_CUSTOMERS = "c"
SORT_SALES = "s"
SORT_NAME = "a"
DEFAULT_SORT = SORT_NEWEST
SALES_DAYS = 30

RESELLER_SORT_OPTIONS: tuple[SortOption, ...] = (
    SortOption(SORT_NEWEST, "جدیدترین"),
    SortOption(SORT_CUSTOMERS, "بیشترین مشتری"),
    SortOption(SORT_SALES, "بیشترین فروش"),
    SortOption(SORT_NAME, "نام"),
)
_SORT_CODES = frozenset(option.code for option in RESELLER_SORT_OPTIONS)
# Orders that count as a sale: paid, whether or not delivery has finished.
SALE_STATUSES = (OrderStatus.PAID.value, OrderStatus.DELIVERING.value, OrderStatus.DELIVERED.value)


@dataclass(frozen=True, slots=True)
class ResellerRow:
    """A reseller and the number the list is sorted by; the other count is not computed (None)."""

    user: BotUser
    customers: int | None = None
    sales: int | None = None


@dataclass(frozen=True, slots=True)
class ResellerPage:
    rows: list[ResellerRow]
    index: int
    count: int
    total: int
    sort: str

    @property
    def is_split(self) -> bool:
        return self.count > 1


def parse_reseller_sort(raw: Any) -> str:
    """A known sort code, else the default: an old or tampered value never fails the list."""
    code = str(raw or "").strip()
    return code if code in _SORT_CODES else DEFAULT_SORT


def _name_key() -> ColumnElement[Any]:
    return func.lower(func.coalesce(func.nullif(func.trim(BotUser.full_name), ""), BotUser.username, ""))


def _customer_counts():
    """Per shop, its customers: attributed to it or recorded as members, each person once."""
    attributed = select(BotUser.reseller_id.label("shop_id"), BotUser.id.label("user_id")).where(
        BotUser.reseller_id.is_not(None)
    )
    members = select(BotUserShop.shop_id.label("shop_id"), BotUserShop.bot_user_id.label("user_id")).where(
        BotUserShop.shop_id.is_not(None)
    )
    people = union(attributed, members).subquery()
    return (
        select(people.c.shop_id, func.count().label("customers"))
        .group_by(people.c.shop_id)
        .subquery()
    )


def _sales(now: datetime):
    """Per shop, the amount of its paid orders over the last ``SALES_DAYS`` days."""
    return (
        select(Order.reseller_id.label("shop_id"), func.sum(Order.amount).label("sales"))
        .where(
            Order.reseller_id.is_not(None),
            Order.status.in_(SALE_STATUSES),
            Order.created_at >= now - timedelta(days=SALES_DAYS),
        )
        .group_by(Order.reseller_id)
        .subquery()
    )


def _metric(sort: str, now: datetime):
    """The count a sort orders by, with the subquery it comes from; None for the name and newest orders."""
    if sort == SORT_CUSTOMERS:
        counts = _customer_counts()
        return counts, func.coalesce(counts.c.customers, 0)
    if sort == SORT_SALES:
        sales = _sales(now)
        return sales, func.coalesce(sales.c.sales, 0)
    return None, None


def _plain_order(sort: str, newest: ColumnElement[Any]) -> list[ColumnElement[Any]]:
    if sort == SORT_NAME:
        name = _name_key()
        # Resellers without any name come last, not first.
        return [(name == "").asc(), name.asc(), newest]
    return [newest]


def _row(sort: str, user: BotUser, value: int | None) -> ResellerRow:
    if sort == SORT_CUSTOMERS:
        return ResellerRow(user=user, customers=int(value or 0))
    return ResellerRow(user=user, sales=int(value or 0))


def _found_by(search: str) -> ColumnElement[bool]:
    """The resellers a search finds, by the person or by the shop, as in the panel's list."""
    clause = reseller_search_clause(search)
    if clause is None:
        return true()
    return BotUser.id.in_(
        select(BotUser.id).join(ResellerProfile, ResellerProfile.user_id == BotUser.id).where(clause)
    )


async def reseller_page(
    session: AsyncSession,
    *,
    sort: str,
    page: int,
    size: int,
    now: datetime | None = None,
    search: str = "",
) -> ResellerPage:
    """Page ``page`` (0-based) of the resellers in ``sort`` order; a page past the end shows the last."""
    sort = parse_reseller_sort(sort)
    is_reseller = (BotUser.role == Role.RESELLER.value) & _found_by(search)
    total = int(await session.scalar(select(func.count()).select_from(BotUser).where(is_reseller)) or 0)
    count = max(1, -(-total // size))
    index = min(max(0, int(page)), count - 1)
    source, value = _metric(sort, now or datetime.now(timezone.utc))
    newest = BotUser.id.desc()
    if value is not None:
        query = select(BotUser, value).outerjoin(source, source.c.shop_id == BotUser.id)
        query = query.where(is_reseller).order_by(value.desc(), newest).offset(index * size).limit(size)
        rows = [_row(sort, user, amount) for user, amount in (await session.execute(query)).all()]
    else:
        plain = select(BotUser).where(is_reseller).order_by(*_plain_order(sort, newest))
        rows = [ResellerRow(user=user) for user in await session.scalars(plain.offset(index * size).limit(size))]
    return ResellerPage(rows=rows, index=index, count=count, total=total, sort=sort)


@dataclass(frozen=True, slots=True)
class ResellerFigures:
    customers: int
    sales: int


async def reseller_figures(session: AsyncSession, shop_id: int, *, now: datetime | None = None) -> ResellerFigures:
    """The two numbers of one reseller, counted as the sorted list counts them."""
    people, sales = _customer_counts(), _sales(now or datetime.now(timezone.utc))
    customers = await session.scalar(select(people.c.customers).where(people.c.shop_id == int(shop_id)))
    amount = await session.scalar(select(sales.c.sales).where(sales.c.shop_id == int(shop_id)))
    return ResellerFigures(int(customers or 0), int(amount or 0))
