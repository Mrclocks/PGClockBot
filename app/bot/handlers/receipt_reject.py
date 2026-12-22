"""Rejecting a receipt in the bot: pick the reason, confirm the serious ones, then reject once.

Callback data (at most 64 bytes): ``payrev:no:<payment>`` opens the picker, ``payrev:rr:<payment>:<ref>``
picks a reason, ``payrev:rc:<payment>:<ref>`` confirms a serious one, ``payrev:rb:<payment>`` goes back to
the list and ``payrev:nx:<payment>`` leaves the receipt pending. Every step checks the reviewer again.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.payments import load_reviewable_payment
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Order, Payment
from app.services import bot_feedback_texts as feedback
from app.services.chat_records import keep_sent
from app.services.db_safe import rollback_quiet
from app.services.orders import reject_payment
from app.services.receipt_reject_reasons import (
    REF_PATTERN,
    RejectReason,
    RejectReasonError,
    button_label,
    get_reason,
    reasons_for_review,
)
from app.services.receipt_rejection import tell_payer_rejected
from app.services.redact import user_safe_error
from app.services.shop_scope import payment_shop_id

logger = logging.getLogger(__name__)
router = Router(name="receipt_reject")

OLD_PICKER = "این فهرست قدیمی است؛ دوباره «رد» را بزنید"


async def _payment_shop(session: AsyncSession, payment: Payment) -> int | None:
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    return payment_shop_id(payment, order)


async def _picker_view(session: AsyncSession, payment: Payment) -> tuple[str, InlineKeyboardMarkup]:
    payment_id = int(payment.id)
    reasons = await reasons_for_review(session, payment, await _payment_shop(session, payment))
    rows = [
        [InlineKeyboardButton(text=button_label(reason.title), callback_data=f"payrev:rr:{payment_id}:{reason.ref}")]
        for reason in reasons
    ]
    rows.append([InlineKeyboardButton(text="↩️ رد نکن", callback_data=f"payrev:nx:{payment_id}")])
    text = f"دلیل رد پرداخت #{payment_id} را انتخاب کنید. متن همان دلیل برای مشتری فرستاده می‌شود."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def _confirm_view(payment_id: int, reason: RejectReason) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"⚠️ پرداخت #{payment_id} با دلیل «{html.escape(reason.title)}» رد شود؟\n\n"
        f"مشتری این متن را می‌بیند:\n<blockquote>{html.escape(reason.customer_text)}</blockquote>"
    )
    rows = [
        [InlineKeyboardButton(text="❌ بله، رد شود", callback_data=f"payrev:rc:{payment_id}:{reason.ref}")],
        [InlineKeyboardButton(text="بازگشت", callback_data=f"payrev:rb:{payment_id}")],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def offer_reasons(callback: CallbackQuery, session: AsyncSession, payment: Payment) -> None:
    """Send the reason picker under the review card; nothing is rejected yet."""
    text, markup = await _picker_view(session, payment)
    await callback.answer()
    if callback.message:
        with keep_sent():  # the picker is removed by its own buttons, not by chat cleanup
            await callback.message.answer(text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^payrev:no:\d{1,12}$"))
async def pay_reject(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    payment = await load_reviewable_payment(callback, session, db_user)
    if payment:
        await offer_reasons(callback, session, payment)


@router.callback_query(F.data.regexp(rf"^payrev:r[rc]:\d{{1,12}}:{REF_PATTERN}$"))
async def pay_reject_with_reason(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    _root, step, raw_id, ref = callback.data.split(":")
    payment = await load_reviewable_payment(callback, session, db_user, payment_id=int(raw_id))
    if not payment:
        return
    try:
        reason = await get_reason(session, await _payment_shop(session, payment), ref)
    except RejectReasonError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    if reason.needs_confirmation and step == "rr":
        await callback.answer()
        if callback.message:
            text, markup = _confirm_view(int(payment.id), reason)
            await safe_edit_text(callback.message, text, reply_markup=markup)
        return
    if await _reject(callback, session, db_user, payment, reason):
        await _drop_picker(callback)


@router.callback_query(F.data.regexp(r"^payrev:rb:\d{1,12}$"))
async def pay_reject_back(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    payment = await load_reviewable_payment(callback, session, db_user)
    if not payment:
        return
    text, markup = await _picker_view(session, payment)
    await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^payrev:nr:"))
async def pay_reject_old_picker(callback: CallbackQuery) -> None:
    """A picker sent before the reasons had codes: its numbers no longer name a reason."""
    await callback.answer(OLD_PICKER, show_alert=True)
    await _drop_picker(callback)


@router.callback_query(F.data.regexp(r"^payrev:nx:\d{1,12}$"))
async def pay_reject_dismiss(callback: CallbackQuery) -> None:
    await callback.answer()
    await _drop_picker(callback)


async def _drop_picker(callback: CallbackQuery) -> None:
    if not callback.message:
        return
    try:
        await callback.message.delete()
    except TelegramAPIError:
        logger.debug("reject reason picker: delete failed", exc_info=True)


async def _reject(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, payment: Payment, reason: RejectReason
) -> bool:
    """Reject once (the claim in ``reject_payment``) and tell the payer why."""
    try:
        await reject_payment(session, payment, db_user.telegram_id, reason=reason, bot=callback.bot)
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(user_safe_error(exc), show_alert=True)
        return False
    await callback.answer(feedback.REJECTED)
    await tell_payer_rejected(session, payment, reason, platform_bot=callback.bot)
    return True
