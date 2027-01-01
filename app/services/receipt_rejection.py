"""The customer's notice after a receipt was rejected: the shop's rejection text and the reason under it.

Every place that rejects a receipt (bot, web panel, Mini App) tells the customer through here, so the notice
reads the same wherever it was rejected and never carries the reason's title, penalty or a staff note.
"""

from __future__ import annotations

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Payment
from app.services.payer_notify import notify_payer
from app.services.personal_texts import general_text
from app.services.receipt_reject_reasons import RejectReason
from app.services.reject_reasons import with_reason
from app.services.shop_scope import payment_shop_id
from app.services.support_button import support_markup
from app.services.users import DEFAULT_SETTINGS, get_all_settings

DEFAULT_REJECT_TEXT = DEFAULT_SETTINGS["payment_reject_text"]
PAYMENT_REJECTED_TITLE = "❌ پرداخت رد شد"


async def tell_payer_rejected(
    session: AsyncSession, payment: Payment, reason: RejectReason, *, platform_bot: Bot | None = None
) -> bool:
    """Send the notice through the payment's own bot; call it after the rejection is committed.

    ``platform_bot`` is a running platform bot, reused only for a platform payment: a shop's notice must go
    through that shop's bot, which ``notify_payer`` finds.
    """
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    shop_id = payment_shop_id(payment, order)
    settings = await get_all_settings(session, reseller_id=shop_id)
    payer = await session.get(BotUser, int(payment.user_id)) if payment.user_id else None
    text, send_kw = general_text(
        settings, settings.get("payment_reject_text") or DEFAULT_REJECT_TEXT, payer, title=PAYMENT_REJECTED_TITLE
    )
    return await notify_payer(
        session,
        payment.user_id,
        title=PAYMENT_REJECTED_TITLE,
        body=with_reason(text, send_kw, reason.customer_text),
        send_kw=send_kw,
        shop_id=shop_id,
        reply_markup=support_markup(),
        bot=platform_bot if shop_id is None else None,
    )
