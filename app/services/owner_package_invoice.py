"""The platform owner asking a representative to pay for a package change.

An invoice is an ordinary package order (``reseller_package_orders``) marked as chosen by the owner. It is
paid on the platform's bot with any method, and applied once when the money arrives.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, ResellerProfile
from app.services.formatting import format_number
from app.services.numbers import to_fa_digits
from app.services.owner_package_change import NOT_FOUND, WAY_CLOSED, change_package, owner_change_view
from app.services.owner_package_notice import send_invoice, tell_representative
from app.services.package_offers import WAY_DIFFERENCE, WAY_FRESH
from app.services.package_upgrade import PRICE_CHANGED
from app.services.platform_identity import deliverable_telegram_id
from app.services.reseller_package import STALE_PAGE
from app.services.reseller_package_orders import format_note
from app.services.reseller_shop_gates import assert_shop_allows_renew

PAY_INVOICE = "invoice"
PAY_WALLET = "wallet"
PAY_FREE = "free"
PAYMENTS = {PAY_INVOICE: "ارسال صورت‌حساب", PAY_WALLET: "کسر از کیف پول", PAY_FREE: "رایگان"}

NO_PAYMENT = "روش پرداخت را انتخاب کنید"
NO_INVOICE_FOR_FRESH = "مبلغ دورهٔ تازه هر روز عوض می‌شود و صورت‌حساب ندارد؛ کیف پول یا رایگان را انتخاب کنید"
NOTHING_TO_PAY = "این تغییر هزینه‌ای ندارد؛ «رایگان» را انتخاب کنید"
NO_TELEGRAM = "این نماینده به تلگرام وصل نیست و صورت‌حساب نمی‌گیرد"


@dataclass(frozen=True, slots=True)
class SentInvoice:
    order_id: int
    amount: int
    is_delivered: bool


async def _open_invoice(session: AsyncSession, user_id: int, note: str, amount: int) -> Order | None:
    """The same invoice sent before and still unpaid; sending again must not make a second one."""
    return await session.scalar(
        select(Order).where(
            Order.user_id == user_id, Order.reseller_id.is_(None), Order.note == note, Order.amount == amount,
            Order.status == OrderStatus.PENDING.value,
        ).order_by(Order.id.desc()).limit(1)
    )


async def invoice_package_change(
    session: AsyncSession, *, user: BotUser, profile: ResellerProfile, plan_id: int, generation: int, way: str,
    agreed_amount: int,
) -> SentInvoice:
    """Make (or repeat) the invoice of the shown price and send it to the representative."""
    if deliverable_telegram_id(user.telegram_id) is None:
        raise ValueError(NO_TELEGRAM)
    await assert_shop_allows_renew(session, profile)
    view = await owner_change_view(session, profile)
    if view.generation != int(generation):
        raise ValueError(STALE_PAGE)
    choice = view.choice(plan_id)
    if choice is None:
        raise ValueError(NOT_FOUND)
    if choice.blocked:
        raise ValueError(choice.blocked)
    chosen = next((one for one in choice.ways if one.way == way), None)
    if chosen is None:
        raise ValueError(WAY_CLOSED)
    if not chosen.may_be_invoiced:
        raise ValueError(NO_INVOICE_FOR_FRESH if way == WAY_FRESH else NOTHING_TO_PAY)
    if chosen.amount != int(agreed_amount):
        raise ValueError(PRICE_CHANGED)
    note = format_note(plan_id, generation, difference=way == WAY_DIFFERENCE, by_owner=True)
    order = await _open_invoice(session, int(user.id), note, chosen.amount)
    if order is None:
        order = Order(
            user_id=int(user.id), plan_id=None, amount=chosen.amount, status=OrderStatus.PENDING.value, note=note,
            reseller_id=None,
        )
        session.add(order)
        await session.commit()
        await session.refresh(order)
    order_id = int(order.id)
    sent = await send_invoice(session, profile, order, plan_name=choice.plan.name, title=chosen.title)
    return SentInvoice(order_id=order_id, amount=chosen.amount, is_delivered=sent)


async def settle_change(
    session: AsyncSession, *, user: BotUser, profile: ResellerProfile, plan_id: int, generation: int, way: str,
    payment: str, agreed_amount: int,
) -> str:
    """Do what the owner chose, tell the representative, and return the sentence every screen shows."""
    if payment not in PAYMENTS:
        raise ValueError(NO_PAYMENT)
    if payment == PAY_INVOICE:
        sent = await invoice_package_change(
            session, user=user, profile=profile, plan_id=plan_id, generation=generation, way=way,
            agreed_amount=agreed_amount,
        )
        if not sent.is_delivered:
            return to_fa_digits(f"صورت‌حساب #{sent.order_id} ساخته شد ولی پیامش به نماینده نرسید؛ باید ربات اصلی را باز کند")
        return to_fa_digits(f"صورت‌حساب #{sent.order_id} به مبلغ {format_number(sent.amount)} تومان فرستاده شد؛ بعد از پرداخت، بسته عوض می‌شود")
    result = await change_package(
        session, user=user, profile=profile, plan_id=plan_id, generation=generation, way=way,
        charge_wallet=payment == PAY_WALLET, agreed_amount=agreed_amount,
    )
    text = f"بسته به «{result['plan_name']}» عوض شد"
    if result["amount"]:
        text += to_fa_digits(f" و {format_number(int(result['amount']))} تومان از کیف پول کم شد")
    warnings = list(result["warnings"])
    await tell_representative(session, profile, result)
    return "؛ ".join([text, *warnings])
