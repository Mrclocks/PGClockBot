"""Package renew/upgrade paid like a plan: an order any enabled method can settle, applied once.

The note freezes the target (``res_pkg:{plan_id}:{generation}``, with ``:d`` for an upgrade that pays
only the difference and ``:o`` for a change the platform owner chose) and ``order.amount`` freezes the
invoice total. Orders belong to the platform (no shop): money goes to the platform's payment
methods. Applying claims the paid order, renews without a second wallet debit, and updates the
profile plan when the target differs. An order whose page is
out of date (another renewal or purchase happened, or the period ended) is refused before it takes
money; one that was paid elsewhere meanwhile gives the money to the wallet. A panel refusal undoes
the subscription change and returns the order to paid. The order notes that it is applied in the
transaction that applies it (``paid_order_mark``), so a retry after a crash only closes it.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, PaymentMethod, PgAdminSubscription, ResellerProfile, delivered_stamp
from app.services.db_safe import rollback_quiet
from app.services.owner_package_change import WAY_RENEW, change_package
from app.services.owner_package_notice import report_problems
from app.services.package_offers import WAY_DIFFERENCE, period_is_running
from app.services.package_upgrade import UPGRADE_CLOSED, upgrade_package
from app.services.representative_plan_settings import CHANGE_OFF, plan_rules
from app.services.representative_shares import mark_limits_changed
from app.services.reseller_shop_gates import assert_shop_allows_renew
from app.services.reseller_package import (
    RELATION_CURRENT,
    STALE_PAGE,
    package_overview,
    renew_package,
)
from app.services.stuck_order_resolution import refund_undelivered_order, tell_customer_refunded

logger = logging.getLogger(__name__)

NOTE_PREFIX = "res_pkg:"
DIFFERENCE_SUFFIX = ":d"
OWNER_SUFFIX = ":o"
_NOTE_RE = re.compile(r"^res_pkg:(\d{1,10}):(\d{1,10})(:d)?(:o)?$")

INVALID_ORDER = "سفارش تمدید پلن نامعتبر است"
NOT_FOR_SHOP_BOT = "پرداخت با روش‌های دیگر فقط در ربات اصلی ممکن است؛ از کیف پول استفاده کنید"
STALE_ORDER = "بعد از ساخت این سفارش، پلن تغییر کرده است و دیگر قابل اعمال نیست؛ سفارش تازه بسازید"
STALE_RETURNED = "بعد از ساخت این سفارش، پلن تغییر کرده بود؛ مبلغ به کیف پول برگشت"
STOPPED_MIDWAY = "پرداخت و پلن ثبت شد ولی کار وسط راه قطع شد؛ حجم، تعداد کاربر، نقش و دسترسی‌های این نماینده را بررسی کنید."


class StalePackageOrder(ValueError):
    """The subscription moved on since the order was made, so the order must not be applied."""

    def __init__(self) -> None:
        super().__init__(STALE_ORDER)


def format_note(plan_id: int, generation: int, *, difference: bool = False, by_owner: bool = False) -> str:
    suffix = (DIFFERENCE_SUFFIX if difference else "") + (OWNER_SUFFIX if by_owner else "")
    return f"{NOTE_PREFIX}{int(plan_id)}:{int(generation)}{suffix}"


def pays_difference(note: str | None) -> bool:
    """True for an upgrade inside the current period; the other package orders start a new period."""
    match = _NOTE_RE.match((note or "").strip())
    return match is not None and match.group(3) is not None


def chosen_by_owner(note: str | None) -> bool:
    """True for an invoice the platform owner sent: its package may differ in role and permissions."""
    match = _NOTE_RE.match((note or "").strip())
    return match is not None and match.group(4) is not None


def parse_note(note: str | None) -> tuple[int, int] | None:
    """``(plan_id, generation)`` frozen on the order, or None when the note is not ours."""
    match = _NOTE_RE.match((note or "").strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


async def create_package_order(
    session: AsyncSession,
    *,
    owner: BotUser,
    profile: ResellerProfile,
    plan_id: int,
    generation: int,
    difference: bool = False,
) -> Order:
    """A pending platform order to renew/upgrade into ``plan_id`` for the generation the page showed.

    ``difference`` is the upgrade inside the current period; its amount is frozen like any other invoice.
    """
    from app.services.pg_admin_subscription import NO_TIME_RENEWAL, assert_move_fits_owner_budget, plan_has_time

    await assert_shop_allows_renew(session, profile)
    overview = await package_overview(session, profile)
    if int(overview.generation) != int(generation):
        raise ValueError(STALE_PAGE)
    choice = next((c for c in overview.choices if int(c.plan.id) == int(plan_id)), None)
    if choice is None:
        if not (await plan_rules(session)).may_change:
            raise ValueError(CHANGE_OFF)
        raise ValueError("پلن پیدا نشد")
    if choice.blocked:
        raise ValueError(choice.blocked)
    if choice.relation != RELATION_CURRENT and overview.sub is not None:
        await assert_move_fits_owner_budget(session, overview.sub, choice.plan)
    if choice.relation == RELATION_CURRENT and not plan_has_time(choice.plan):
        raise ValueError(NO_TIME_RENEWAL)
    if difference:
        offer = next((o for o in choice.offers if o.way == WAY_DIFFERENCE), None)
        if offer is None:
            raise ValueError(UPGRADE_CLOSED)
        amount = offer.amount
    else:
        amount = int(choice.invoice.get("total") or 0)
    if amount <= 0:
        raise ValueError(INVALID_ORDER)
    note = format_note(plan_id, generation, difference=difference)
    if parse_note(note) is None:
        raise ValueError(INVALID_ORDER)
    order = Order(
        user_id=int(owner.id),
        plan_id=None,
        amount=amount,
        status=OrderStatus.PENDING.value,
        note=note,
        reseller_id=None,
    )
    session.add(order)
    await session.commit()
    await session.refresh(order)
    return order


async def _set_state(
    session: AsyncSession,
    order_id: int,
    *,
    expected: str,
    status: str,
    pending: bool,
) -> bool:
    result = await session.execute(
        update(Order)
        .where(Order.id == order_id, Order.status == expected)
        .values(status=status, service_mutation_pending=pending, **delivered_stamp(status))
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount == 1)


async def _subscription_of(session: AsyncSession, order: Order) -> PgAdminSubscription | None:
    from app.services.pg_admin_subscription import get_subscription
    from app.services.resellers import get_reseller_profile

    profile = await get_reseller_profile(session, int(order.user_id))
    uname = ((profile.pg_admin_username if profile is not None else None) or "").strip()
    return await get_subscription(session, uname) if uname else None


async def assert_package_order_open(session: AsyncSession, order: Order) -> None:
    """Refuse an out-of-date order before it takes money or is applied."""
    parsed = parse_note(order.note)
    if parsed is None or order.reseller_id is not None:
        raise ValueError(INVALID_ORDER)
    sub = await _subscription_of(session, order)
    if sub is None or int(sub.renew_generation or 0) != parsed[1]:
        raise StalePackageOrder()
    if pays_difference(order.note) and not period_is_running(sub, datetime.now(timezone.utc)):
        raise StalePackageOrder()


async def _return_stale_payment(session: AsyncSession, order: Order) -> bool:
    """Money that arrived through another method goes to the wallet; a wallet payment is undone by its checkout."""
    if order.payment_method == PaymentMethod.WALLET.value:
        return False
    try:
        result = await refund_undelivered_order(session, order, now=datetime.now(timezone.utc))
    except ValueError:
        logger.warning("stale package order %s was not refunded", int(order.id), exc_info=True)
        return False
    finally:
        await session.refresh(order)
    await tell_customer_refunded(session, result)
    return True


async def _apply(session: AsyncSession, order: Order) -> None:
    from app.services.resellers import get_reseller_profile

    plan_id, generation = parse_note(order.note) or (0, 0)
    profile = await get_reseller_profile(session, int(order.user_id))
    owner = await session.get(BotUser, int(order.user_id))
    # ``renew_package`` checks the shop itself: one that ended while the payment waited still renews.
    if profile is None or owner is None:
        raise ValueError(INVALID_ORDER)
    await assert_package_order_open(session, order)
    if chosen_by_owner(order.note):
        result = await change_package(
            session, user=owner, profile=profile, plan_id=plan_id, generation=generation,
            way=WAY_DIFFERENCE if pays_difference(order.note) else WAY_RENEW, charge_wallet=False,
            collected=int(order.amount or 0), order_id=int(order.id),
        )
        await report_problems(session, owner, result["warnings"])
        return
    if pays_difference(order.note):
        await upgrade_package(
            session, owner=owner, profile=profile, plan_id=plan_id, generation=generation, way=WAY_DIFFERENCE,
            collected=int(order.amount or 0), order_id=int(order.id),
        )
        return
    await renew_package(
        session, owner=owner, profile=profile, plan_id=plan_id, generation=generation, charge_wallet=False,
        collected=int(order.amount or 0), order_id=int(order.id),
    )


async def _finish_stopped(session: AsyncSession, order: Order) -> None:
    """The change is saved but its later steps may be missing: write the limits again and tell the platform owner."""
    from app.services.resellers import get_reseller_profile

    order_id = int(order.id)
    logger.warning("package order %s was applied by an attempt that stopped; closing it", order_id)
    try:
        profile = await get_reseller_profile(session, int(order.user_id))
        user = await session.get(BotUser, int(order.user_id))
        if profile is None or user is None:
            return
        await mark_limits_changed(session, profile.pg_admin_username)
        await session.commit()
        await report_problems(session, user, [STOPPED_MIDWAY])
    except Exception:
        # The money is settled and the change is saved: a notice that fails must not leave the order open.
        logger.warning("what follows package order %s was not finished", order_id, exc_info=True)
        await rollback_quiet(session)
        await session.refresh(order)


async def _close(session: AsyncSession, order: Order) -> Order:
    await _set_state(
        session, int(order.id), expected=OrderStatus.DELIVERING.value, status=OrderStatus.DELIVERED.value, pending=False,
    )
    await session.commit()
    await session.refresh(order)
    return order


async def apply_package_order(session: AsyncSession, order: Order) -> Order:
    """Apply a paid package renew/upgrade once; see the module docstring for failure handling."""
    if parse_note(order.note) is None or order.reseller_id is not None:
        raise ValueError(INVALID_ORDER)
    order_id = int(order.id)
    if not await _set_state(
        session,
        order_id,
        expected=OrderStatus.PAID.value,
        status=OrderStatus.DELIVERING.value,
        pending=True,
    ):
        await session.refresh(order)
        if order.status == OrderStatus.DELIVERED.value:
            return order
        raise ValueError("سفارش تمدید پلن قابل پردازش نیست")
    await session.commit()
    await session.refresh(order)

    try:
        if order.delivered_at is None:
            await _apply(session, order)
        else:
            # An earlier attempt stopped after the change: applying it again or a refund would both be wrong.
            await _finish_stopped(session, order)
    except Exception as exc:
        await rollback_quiet(session)
        await session.refresh(order)
        if order.delivered_at is not None:
            logger.exception("package order %s is applied but a later step failed", order_id)
            await _finish_stopped(session, order)
            return await _close(session, order)
        await _set_state(
            session,
            order_id,
            expected=OrderStatus.DELIVERING.value,
            status=OrderStatus.PAID.value,
            pending=False,
        )
        await session.commit()
        await session.refresh(order)
        if isinstance(exc, StalePackageOrder) and await _return_stale_payment(session, order):
            raise ValueError(STALE_RETURNED) from exc
        raise

    return await _close(session, order)
