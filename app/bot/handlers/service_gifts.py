"""«دریافت سرویس» in «🎁 هدیه‌های من»: turning a service gift into a new service.

The screens parse the callback, ask ``service_gift_delivery`` and render. The gift id is checked
against the customer and the shop of this bot by the service before anything is created.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.reward_gifts import LIST_CALLBACK, TITLE, grant_ids, render_gift_list
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Order
from app.services import bot_feedback_texts as feedback
from app.services.delivery import send_delivery_to_user
from app.services.formatting import format_message
from app.services.notifications import notify_new_subscription
from app.services.redact import user_safe_error
from app.services.reward_grant_apply import GiftInReview
from app.services.reward_grants import GrantStatus, customer_grant, grant_amount_label, is_service_grant
from app.services.service_gift_delivery import claim_service_gift
from app.services.users import current_shop_reseller_id, get_all_settings

router = Router(name="service_gifts")
logger = logging.getLogger(__name__)

CONFIRM_TEXT = "یک سرویس تازه از پلن <b>{plan}</b> برای شما ساخته شود؟\nبعد از ساخت، لینک اشتراک همین‌جا ارسال می‌شود."


@router.callback_query(F.data.startswith("rg:s:"))
async def service_gift_confirm(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    ids = grant_ids(callback.data, 1)
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        grant = await customer_grant(session, user_id=int(db_user.id), shop_id=current_shop_reseller_id(),
                                     grant_id=ids[0])
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    if not is_service_grant(grant) or grant.status != GrantStatus.AVAILABLE:
        await callback.answer("این هدیه الان قابل دریافت نیست", show_alert=True)
        await render_gift_list(callback, session, db_user)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ ساخت سرویس", callback_data=f"rg:sy:{int(grant.id)}")],
        [kb.back_button(ui, LIST_CALLBACK)],
    ])
    body = CONFIRM_TEXT.format(plan=html.escape(grant.plan_name or grant_amount_label(grant)))
    if callback.message:
        await safe_edit_text(callback.message, format_message(TITLE, body), reply_markup=markup)


@router.callback_query(F.data.startswith("rg:sy:"))
async def service_gift_claim(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    ids = grant_ids(callback.data, 1)
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        order = await claim_service_gift(session, user_id=int(db_user.id), shop_id=current_shop_reseller_id(),
                                         grant_id=ids[0])
    except GiftInReview as exc:
        await callback.answer()
        await _show(callback, session, f"🔎 {html.escape(str(exc))}")
        return
    except ValueError as exc:
        await callback.answer(user_safe_error(exc, limit=190), show_alert=True)
        await render_gift_list(callback, session, db_user)
        return
    await callback.answer("سرویس ساخته شد ✅")
    await _show(callback, session, "✅ سرویس هدیه ساخته شد؛ لینک اشتراک در پیام بعد آمده است.")
    await _announce(callback, session, db_user, order)


async def _show(callback: CallbackQuery, session: AsyncSession, body: str) -> None:
    ui = await get_all_settings(session)
    markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, LIST_CALLBACK)]])
    if callback.message:
        await safe_edit_text(callback.message, format_message(TITLE, body), reply_markup=markup)


async def _announce(callback: CallbackQuery, session: AsyncSession, customer: BotUser, order: Order) -> None:
    """The service card to the customer and the new-subscription notice to staff; both optional."""
    try:
        await send_delivery_to_user(callback.bot, customer.telegram_id, session, None, order)
    except Exception:  # noqa: BLE001 - the service exists; the customer still finds it in «سرویس‌های من»
        logger.warning("service gift delivery message failed order=%s", order.id, exc_info=True)
    try:
        await notify_new_subscription(
            callback.bot, session, order=order, user_tg_id=customer.telegram_id,
            user_name=customer.full_name or customer.username, needs_approval=False,
        )
    except Exception:  # noqa: BLE001 - a staff notice is optional
        logger.warning("service gift staff notice failed order=%s", order.id, exc_info=True)
