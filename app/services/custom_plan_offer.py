"""Custom plan (پلن دلخواه) on sale outside the bot chat: offers, price quotes and the checkout.

The rules are the bot's, read through ``category_sales``: the shop-wide custom plan is sold
when the shop switched it on, linked it to PasarGuard (a shop never inherits the platform's
link) and sells at least one catalog plan; a category's custom plan when the category sells
one and has a link of its own or the shop's. ``create_custom_order`` checks all of it again
when the order is made.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Plan, PlanCategory, PlanCategorySales
from app.services.catalog_pricing import PriceQuote, PriceTarget, active_discounts, assert_expected_price, quote_price
from app.services.category_sales import CustomScope, custom_category_ids, custom_link, custom_scope, custom_terms
from app.services.custom_plans import CUSTOM_ORDER_NOTE
from app.services.discount_checkout import (
    OPEN_CHECKOUT_WINDOW,
    Checkout,
    assert_code_attempts_left,
    clean_code,
    order_checkout,
    reserve_code_on_order,
)
from app.services.orders import calc_custom_plan_price, cancel_order, create_custom_order
from app.services.users import on

CUSTOM_PLAN_NAME = "پلن دلخواه"
CUSTOM_UNAVAILABLE = "پلن دلخواه در دسترس نیست"
PRICE_CHANGED = "قیمت تغییر کرده است؛ صفحه را تازه کنید و دوباره تأیید کنید"
# Category custom plans listed on one shop screen.
CATEGORY_OFFER_LIMIT = 50
# Unpaid custom orders one customer may hold in one shop (each keeps a hidden plan row).
OPEN_CUSTOM_CHECKOUT_LIMIT = 3


def _owned_by(column, shop_id: int | None):
    return column.is_(None) if shop_id is None else column == int(shop_id)


async def _sells_catalog_plan(session: AsyncSession, shop_id: int | None) -> bool:
    return bool(await session.scalar(select(exists().where(
        Plan.is_active.is_(True), Plan.is_trial.is_(False), _owned_by(Plan.owner_reseller_id, shop_id),
    ))))


async def available_custom_scope(
    session: AsyncSession,
    ui: dict,
    *,
    shop_id: int | None,
    category_id: int | None = None,
    plans: Sequence[Plan] | None = None,
) -> CustomScope | None:
    """The custom plan of ``shop_id`` (``category_id`` None) or of one of its categories, if on sale.

    ``plans``, the shop's active catalog when the caller already has it, saves a query.
    """
    try:
        scope = await custom_scope(session, ui, category_id=category_id, shop_id=shop_id)
    except ValueError:
        return None
    if category_id is None and not on(ui.get("custom_plan_enabled")):
        return None
    if not (await custom_link(session, scope, shop_id=shop_id)).is_set:
        return None
    if category_id is not None:
        return scope
    if plans is not None:
        return scope if any(not p.is_trial for p in plans) else None
    return scope if await _sells_catalog_plan(session, shop_id) else None


def _offer_payload(scope: CustomScope, name: str) -> dict:
    terms = custom_terms(scope.ui)
    return {
        "category_id": scope.category_id,
        "name": name,
        "min_gb": terms.min_gb, "max_gb": terms.max_gb,
        "min_days": terms.min_days, "max_days": terms.max_days,
    }


async def _category_names(session: AsyncSession, ids: set[int], shop_id: int | None) -> list[tuple[int, str]]:
    """(id, name) of the shop's categories in ``ids``, in menu order; loads their sales rows too."""
    rows = await session.execute(
        select(PlanCategory, PlanCategorySales)
        .join(PlanCategorySales, PlanCategorySales.category_id == PlanCategory.id)
        .where(PlanCategory.id.in_(ids), _owned_by(PlanCategory.owner_reseller_id, shop_id))
        .order_by(PlanCategory.sort_order, PlanCategory.id)
        .limit(CATEGORY_OFFER_LIMIT)
    )
    return [(int(category.id), category.name) for category, _sales in rows.all()]


async def custom_plan_offers(
    session: AsyncSession, ui: dict, *, shop_id: int | None, plans: Sequence[Plan] | None = None
) -> list[dict]:
    """Every custom plan the shop sells: its own first, then each category's, with their ranges."""
    offers: list[dict] = []
    shop_wide = await available_custom_scope(session, ui, shop_id=shop_id, plans=plans)
    if shop_wide is not None:
        offers.append(_offer_payload(shop_wide, CUSTOM_PLAN_NAME))
    ids = await custom_category_ids(session, ui, shop_id=shop_id)
    if not ids:
        return offers
    # The rows are now in the session, so each scope below reads them without a query.
    for category_id, name in await _category_names(session, ids, shop_id):
        scope = await available_custom_scope(session, ui, shop_id=shop_id, category_id=category_id)
        if scope is not None:
            offers.append(_offer_payload(scope, f"{CUSTOM_PLAN_NAME} — {name}"))
    return offers


def _checked_size(scope: CustomScope, *, gb: int, days: int) -> None:
    terms = custom_terms(scope.ui)
    if not terms.min_gb <= gb <= terms.max_gb:
        raise ValueError(f"حجم باید بین {terms.min_gb} تا {terms.max_gb} باشد")
    if not terms.min_days <= days <= terms.max_days:
        raise ValueError(f"مدت باید بین {terms.min_days} تا {terms.max_days} باشد")


@dataclass(frozen=True, slots=True)
class CustomChoice:
    """The custom plan picked (the shop's, or a category's) and the size chosen."""

    shop_id: int | None
    category_id: int | None
    gb: int
    days: int


async def quote_custom_plan(session: AsyncSession, ui: dict, choice: CustomChoice) -> PriceQuote:
    """The price of ``choice`` after the shop's catalog discounts for custom plans, as the bot quotes it."""
    scope = await available_custom_scope(session, ui, shop_id=choice.shop_id, category_id=choice.category_id)
    if scope is None:
        raise ValueError(CUSTOM_UNAVAILABLE)
    _checked_size(scope, gb=choice.gb, days=choice.days)
    terms = custom_terms(scope.ui)
    base = calc_custom_plan_price(
        gb=choice.gb, days=choice.days, price_per_gb=terms.price_per_gb, price_per_day=terms.price_per_day,
    )
    return quote_price(PriceTarget(base, kind="custom"), await active_discounts(session, shop_id=choice.shop_id))


async def _assert_custom_checkout_room(session: AsyncSession, user_id: int, shop_id: int | None) -> None:
    open_count = await session.scalar(
        select(func.count()).select_from(Order).where(
            Order.user_id == int(user_id),
            _owned_by(Order.reseller_id, shop_id),
            Order.note == CUSTOM_ORDER_NOTE,
            Order.status == OrderStatus.PENDING.value,
            Order.created_at >= datetime.now(timezone.utc) - OPEN_CHECKOUT_WINDOW,
        )
    )
    if int(open_count or 0) >= OPEN_CUSTOM_CHECKOUT_LIMIT:
        raise ValueError("چند سفارش پلن دلخواهِ پرداخت‌نشده دارید؛ ابتدا آن‌ها را پرداخت یا لغو کنید")


async def start_custom_checkout(
    session: AsyncSession,
    ui: dict,
    choice: CustomChoice,
    *,
    user_id: int,
    expected_price: int,
    code: object = None,
) -> Checkout:
    """Create the buyer's unpaid custom order at the price they confirmed, with an optional code reserved.

    The caller has set the shop context to ``choice.shop_id``. The order is then paid or
    cancelled through ``discount_checkout.pay_checkout`` / ``cancel_checkout``.
    """
    quote = await quote_custom_plan(session, ui, choice)
    assert_expected_price(quote, expected_price)
    clean = clean_code(code) if code is not None else None
    if clean is not None:
        assert_code_attempts_left(user_id)
    await _assert_custom_checkout_room(session, user_id, choice.shop_id)
    order = await create_custom_order(
        session, user_id=user_id, data_limit_gb=choice.gb, duration_days=choice.days, category_id=choice.category_id,
    )
    if int(order.amount) != quote.price:
        # Terms or a discount changed between the quote and the order: never charge an unseen price.
        await cancel_order(session, order, note="mini app custom plan price changed")
        raise ValueError(PRICE_CHANGED)
    if clean is None:
        return order_checkout(order)
    return await reserve_code_on_order(session, order, user_id=user_id, code=clean)
