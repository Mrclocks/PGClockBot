"""The discount code a plan reservation holds, from paying until its renewal order exists.

A reservation is paid long before its order is created, so the code is taken without an order (a
``ChargeCodeUse`` or a club coupon with no order id) in the commit that debits the wallet. The
activation hands that hold to the renewal order, which then follows the normal order path; a refund
gives the use back. A reservation counts as a renewal of its plan for every rule of the code.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ChargeCode,
    ChargeCodeUse,
    LoyaltyDiscountEntitlement,
    Order,
    Plan,
    RandomDiscount,
    ServiceReservation,
)
from app.services.gift_codes import give_back_use
from app.services.loyalty import release_loyalty_hold, reserve_loyalty_discount
from app.services.order_discounts import LOYALTY_CODE_PREFIX, record_code_discount
from app.services.orders import _release_discount_code, _reserve_discount_code

INVALID_CODE = "کد تخفیف نامعتبر است"
RANDOM_CODE_UNSUPPORTED = "این کد برای رزرو بسته قابل استفاده نیست؛ هنگام خرید یا تمدید از آن استفاده کنید."


@dataclass(frozen=True, slots=True)
class HeldCode:
    code: str
    amount: int


async def hold_code(
    session: AsyncSession, *, user_id: int, shop_id: int | None, service_id: int, plan: Plan, price: int, code: str
) -> HeldCode:
    """Take one use of ``code`` for reserving ``plan``, inside the caller's transaction."""
    normalized = "".join(code.split()).upper()
    # Never added to the session: the code rules read the purchase from an order.
    basis = Order(
        user_id=int(user_id), plan_id=int(plan.id), service_id=int(service_id), reseller_id=shop_id,
        amount=int(price), note=f"renew:{int(service_id)}",
    )
    if normalized.startswith(LOYALTY_CODE_PREFIX):
        amount, used = await reserve_loyalty_discount(
            session, user_id=int(user_id), code=normalized, order=basis, base_amount=int(price)
        )
        return HeldCode(used, int(amount))
    await _refuse_random_code(session, normalized, shop_id)
    amount, used = await _reserve_discount_code(session, normalized, int(price), order=basis)
    if not used or amount <= 0:
        raise ValueError(INVALID_CODE)
    return HeldCode(used, int(amount))


async def _refuse_random_code(session: AsyncSession, code: str, shop_id: int | None) -> None:
    """A random draw belongs to an order's payment window, which a reservation has not."""
    found = await session.scalar(
        select(RandomDiscount.id)
        .where(RandomDiscount.shop_key == (shop_id or 0), RandomDiscount.code == code, RandomDiscount.is_active.is_(True))
        .limit(1)
    )
    if found is not None:
        raise ValueError(RANDOM_CODE_UNSUPPORTED)


async def preview_code(
    session: AsyncSession, *, user_id: int, shop_id: int | None, service_id: int, plan: Plan, price: int, code: str
) -> HeldCode:
    """What ``code`` would take off, by the same checks as paying; nothing is taken."""
    savepoint = await session.begin_nested()
    try:
        return await hold_code(
            session, user_id=user_id, shop_id=shop_id, service_id=service_id, plan=plan, price=price, code=code
        )
    finally:
        await savepoint.rollback()


def _held_use(code: str, user_id: int):
    """One use of ``code`` this customer holds without an order; such uses are interchangeable."""
    return (
        select(ChargeCodeUse.id)
        .join(ChargeCode, ChargeCode.id == ChargeCodeUse.charge_code_id)
        .where(
            ChargeCode.code == code, ChargeCodeUse.user_id == int(user_id),
            ChargeCodeUse.order_id.is_(None), ChargeCodeUse.status == "reserved",
        )
        .limit(1)
        .scalar_subquery()
    )


async def release_held_code(session: AsyncSession, reservation: ServiceReservation) -> None:
    """Give the code back when its reservation is refunded; the caller claimed the refund and commits."""
    code = reservation.discount_code
    if not code:
        return
    if code.startswith(LOYALTY_CODE_PREFIX):
        await release_loyalty_hold(session, code=code, user_id=int(reservation.user_id))
        return
    code_id = await session.scalar(select(ChargeCode.id).where(ChargeCode.code == code))
    if code_id is None:
        await _release_discount_code(session, code)
        return
    released = await session.execute(
        update(ChargeCodeUse).where(ChargeCodeUse.id == _held_use(code, reservation.user_id))
        .values(status="released").execution_options(synchronize_session=False)
    )
    await give_back_use(session, int(code_id), int(released.rowcount or 0))


async def hand_code_to_order(session: AsyncSession, reservation: ServiceReservation, order: Order) -> None:
    """Move the hold onto the renewal order made from the reservation, inside its commit."""
    code = reservation.discount_code
    if not code:
        return
    if code.startswith(LOYALTY_CODE_PREFIX):
        await session.execute(
            update(LoyaltyDiscountEntitlement)
            .where(
                LoyaltyDiscountEntitlement.code == code, LoyaltyDiscountEntitlement.user_id == int(reservation.user_id),
                LoyaltyDiscountEntitlement.status == "reserved", LoyaltyDiscountEntitlement.reserved_order_id.is_(None),
            )
            .values(reserved_order_id=int(order.id))
            .execution_options(synchronize_session=False)
        )
    else:
        await session.execute(
            update(ChargeCodeUse).where(ChargeCodeUse.id == _held_use(code, reservation.user_id))
            .values(order_id=int(order.id)).execution_options(synchronize_session=False)
        )
    await record_code_discount(session, order, amount=int(reservation.discount_amount))
