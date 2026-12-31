"""Mini App wallet purchase: one order per request, the required service name, staff free checkout and the code field.

The same rules as the bot's payment screen, through the same services: a shop with
``custom_service_name`` (or the platform with its switch on) requires a name before
paying, and the shop owner with ``free_checkout`` may take their own order free.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus
from app.services.custom_service_name import (
    NAME_REQUIRED,
    name_order_at_checkout,
    name_step_enabled,
    normalize_service_name,
)
from app.services import orders
from app.services.db_safe import rollback_quiet
from app.services.funnel_events import STEP_PAY_START, record_order_funnel
from app.services.miniapp_shop import MiniScope
from app.services.purchase_requests import (
    PurchaseInProgress,
    close_failed_trial,
    create_purchase,
    find_purchase,
    parse_purchase_key,
)
from app.services.redact import user_safe_error
from app.services.staff_free_checkout import deliver_staff_free_order, may_use_staff_free
from app.services.users import on

logger = logging.getLogger(__name__)

STAFF_FREE_MODE = "staff_free"
# The same switch hides the bot's «کد تخفیف» button on the payment screen.
DISCOUNT_CODE_SWITCH = "pay_discount_enabled"
DISCOUNT_CODE_DISABLED = "کد تخفیف غیرفعال است"
SERVICE_NAME_MAX_INPUT = 64
DELIVERY_UNDER_REVIEW = (
    "پنل به ساخت سرویس پاسخ نداد. سفارش در «تحویل‌های ناموفق» ثبت شد؛ سفارش دیگری ثبت نکنید."
)
DELIVERY_FAILED = "ساخت سرویس ناموفق بود؛ سفارش لغو شد. دوباره تلاش کنید."


def discount_codes_enabled(ui: Mapping[str, object]) -> bool:
    """Whether the shop lets customers type a discount code at checkout."""
    return on(ui.get(DISCOUNT_CODE_SWITCH))


async def checkout_options(
    session: AsyncSession, user: BotUser, scope: MiniScope, *, ui: Mapping[str, object]
) -> dict[str, bool]:
    """What the checkout card shows: a required name field, the staff free button and the code field."""
    return {
        "service_name_required": await name_step_enabled(session, scope.shop_id),
        # The platform Mini App has no commerce for its owner, so only a shop owner gets it.
        "staff_free": scope.is_shop and await may_use_staff_free(session, user, shop_owner_id=scope.shop_id),
        "discount_code_enabled": discount_codes_enabled(ui),
    }


def service_name_field(body: dict) -> str | None:
    raw = body.get("service_name")
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) > SERVICE_NAME_MAX_INPUT:
        raise HTTPException(400, "نام سرویس نامعتبر است")
    return raw


def is_staff_free_request(body: dict) -> bool:
    return body.get("mode") == STAFF_FREE_MODE


async def check_buy_extras(
    session: AsyncSession, user: BotUser, scope: MiniScope, *, staff_free: bool, service_name: str | None
) -> None:
    """Refuse before an order exists: a missing or invalid required name, or free checkout without the right."""
    if staff_free and not (
        scope.is_shop and await may_use_staff_free(session, user, shop_owner_id=scope.shop_id)
    ):
        raise HTTPException(403, "دریافت رایگان برای شما فعال نیست")
    if not await name_step_enabled(session, scope.shop_id):
        return
    if not (service_name or "").strip():
        raise HTTPException(400, NAME_REQUIRED)
    try:
        normalize_service_name(service_name)
    except ValueError as exc:
        raise HTTPException(400, user_safe_error(exc)) from None


@dataclass(frozen=True, slots=True)
class PurchaseRequest:
    """What the buyer confirmed; ``key`` is the same for every repeat of one purchase."""

    plan_id: int
    price: int | None
    key: str | None
    staff_free: bool
    service_name: str | None


def purchase_request(body: object) -> PurchaseRequest:
    if not isinstance(body, dict):
        raise HTTPException(400, "bad json")
    try:
        plan_id = int(body.get("plan_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "plan_id required") from None
    try:
        key = parse_purchase_key(body.get("request_key"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return PurchaseRequest(
        plan_id=plan_id, price=body.get("price"), key=key, staff_free=is_staff_free_request(body),
        service_name=service_name_field(body),
    )


async def purchase_already_made(
    session: AsyncSession, ask: PurchaseRequest, *, user_id: int, shop_id: int | None
) -> Order | None:
    """The order a repeat of this request made; 409 while that one is still being delivered."""
    try:
        return await find_purchase(session, key=ask.key, user_id=user_id, shop_id=shop_id, plan_id=ask.plan_id)
    except PurchaseInProgress as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


async def check_purchase_open(
    session: AsyncSession, user: BotUser, scope: MiniScope, ask: PurchaseRequest, *, made: Order | None,
    ui: Mapping[str, object],
) -> None:
    """Refuse what may not be bought this way now; a delivered purchase is past these rules."""
    if made is not None and made.status == OrderStatus.DELIVERED.value:
        return
    await check_buy_extras(session, user, scope, staff_free=ask.staff_free, service_name=ask.service_name)
    if not ask.staff_free and not on(ui.get("pay_wallet_enabled")):
        raise HTTPException(403, "پرداخت با کیف پول غیرفعال است")


async def purchase(
    session: AsyncSession, user: BotUser, ask: PurchaseRequest, *, shop_id: int | None, made: Order | None
) -> tuple[Order, bool]:
    """Pay and deliver one purchase; True beside an order that a repeat of it had already delivered."""
    if made is not None and made.status == OrderStatus.DELIVERED.value:
        return made, True
    user_id = int(user.id)
    try:
        order = made or await create_purchase(
            session, key=ask.key, user_id=user_id, shop_id=shop_id, plan_id=ask.plan_id, expected_price=ask.price
        )
        await record_order_funnel(session, order, STEP_PAY_START, key=f"pay_start:order:{order.id}")
        await _name(session, order, buyer_id=user_id, raw=ask.service_name)
        await session.refresh(user)
        if ask.staff_free:
            return await deliver_free(session, order, user), False
        return await _pay(session, order, user), False
    except ValueError as exc:
        # A repeat that ran beside this one may have taken the order; then this is not a failed purchase.
        await rollback_quiet(session)
        try:
            twin = await find_purchase(
                session, key=ask.key, user_id=user_id, shop_id=shop_id, plan_id=ask.plan_id
            )
        except PurchaseInProgress as busy:
            shown = busy if isinstance(exc, orders.OrderAlreadyClaimed) else exc
            raise HTTPException(409, user_safe_error(shown)) from exc
        except ValueError:
            raise exc from None
        if twin is not None and twin.status == OrderStatus.DELIVERED.value:
            return twin, True
        raise


async def _name(session: AsyncSession, order: Order, *, buyer_id: int, raw: str | None) -> None:
    order_id = int(order.id)
    try:
        await name_order_at_checkout(session, order, buyer_id=buyer_id, raw=raw)
    except ValueError:
        await close_failed_trial(session, order_id)
        raise


async def _pay(session: AsyncSession, order: Order, user: BotUser) -> Order:
    order_id = int(order.id)
    try:
        return await orders.pay_with_wallet(session, order, user)
    except Exception:
        # Settles only a trial that was not delivered; the caller reports the failure.
        await close_failed_trial(session, order_id)
        raise


async def deliver_free(session: AsyncSession, order: Order, user: BotUser) -> Order:
    """Take the order free and deliver it now; a failure becomes a clear HTTP error."""
    delivered, stuck, error = await deliver_staff_free_order(session, order, actor_id=int(user.id))
    if delivered is not None:
        return delivered
    logger.warning("mini staff free delivery failed order=%s", order.id, exc_info=error)
    raise HTTPException(502, DELIVERY_UNDER_REVIEW if stuck is not None else DELIVERY_FAILED)
