"""Emergency service in the bot: the customer asks from «⚙️ بیشتر», staff approve or reject from the alert.

Every step re-resolves the customer's service or the operator's shop and permission; an id in a
callback is only a lookup key inside that scope.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.cancellation_review import review_scope
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ServiceEmergency, UserService
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_message, format_toman
from app.services.emergency_notices import APPLIED_TEXT, remove_staff_cards, staff_outcome_text, tell_customer
from app.services.notifications import notify_service_emergency
from app.services.numbers import to_fa_digits
from app.services.service_emergency import (
    STATUS_APPLIED,
    STATUS_LABELS,
    STATUS_REJECTED,
    EmergencyError,
    approve_emergency,
    desk_policy,
    reject_emergency,
    request_emergency,
)
from app.services.service_scope import customer_may_use_service
from app.services.users import current_shop_reseller_id, get_all_settings

logger = logging.getLogger(__name__)
router = Router(name="service_emergency")

PERMISSIONS = ("emergency_service",)
ID = r"(\d{1,10})"
ASK_TEXT = (
    "حجم یا زمان سرویس <b>{name}</b> تمام شده است.\n"
    "با سرویس اضطراری <b>{gb} گیگ</b> و <b>{hours} ساعت</b> می‌گیرید تا بتوانید سرویس را تمدید کنید.\n"
    "هر سرویس هر {cooldown} روز فقط یک بار سرویس اضطراری می‌گیرد."
)
PENDING_TEXT = "درخواست سرویس اضطراری ثبت شد؛ بعد از تأیید پشتیبانی خبر می‌دهیم."


def _back(service_id: int, ui: dict | None) -> list[InlineKeyboardButton]:
    return [kb.back_button(ui, f"svc:more:{int(service_id)}")]


async def _own_service(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> UserService | None:
    service_id = int((callback.data or "").rsplit(":", 1)[-1])
    service = await session.get(UserService, service_id)
    if not await customer_may_use_service(session, service, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return None
    return service


def _name(service: UserService | None, fallback: int) -> str:
    return html.escape(getattr(service, "pg_username", None) or f"#{fallback}")


@router.callback_query(F.data.regexp(rf"^svc:emg:{ID}$"))
async def emergency_ask(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    service = await _own_service(callback, session, db_user)
    if service is None:
        return
    ui = await get_all_settings(session)
    policy = await desk_policy(session, ui, current_shop_reseller_id())
    if not policy.enabled:
        await callback.answer("سرویس اضطراری در این فروشگاه فعال نیست", show_alert=True)
        return
    await callback.answer()
    text = ASK_TEXT.format(name=_name(service, service.id), gb=to_fa_digits(policy.gb),
                           hours=to_fa_digits(policy.hours), cooldown=to_fa_digits(policy.cooldown_days))
    text += f"\n💳 هزینه: <b>{format_toman(policy.price)}</b> از کیف پول، هنگام تأیید." if policy.price else "\n🎁 رایگان."
    rows = [[InlineKeyboardButton(text="🆘 درخواست سرویس اضطراری", callback_data=f"svc:emgok:{service.id}")],
            _back(service.id, ui)]
    if callback.message:
        await safe_edit_text(callback.message, format_message("🆘 سرویس اضطراری", text),
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.regexp(rf"^svc:emgok:{ID}$"))
async def emergency_request(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    service = await _own_service(callback, session, db_user)
    if service is None:
        return
    ui = await get_all_settings(session)
    service_id, name = int(service.id), _name(service, service.id)
    try:
        row = await request_emergency(session, db_user, service_id, shop_id=current_shop_reseller_id(), ui=ui)
    except EmergencyError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    if row.status == STATUS_APPLIED:
        text = APPLIED_TEXT.format(name=name, gb=to_fa_digits(row.gb), hours=to_fa_digits(row.hours))
    else:
        text = PENDING_TEXT
        await _alert_staff(callback.bot, session, row)
    if callback.message:
        await safe_edit_text(callback.message, text,
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=[_back(service_id, ui)]))


async def _alert_staff(bot: Bot, session: AsyncSession, row: ServiceEmergency) -> None:
    try:
        await notify_service_emergency(bot, session, row)
        # Another admin may have decided while the alert was still going out to the others.
        await session.refresh(row)
        await remove_staff_cards(session, row, bot=bot)
    except (TelegramAPIError, OSError):
        # The request is saved and listed on the web page; only the alert is lost.
        logger.warning("emergency staff alert failed request=%s", row.id, exc_info=True)


@router.callback_query(F.data.regexp(rf"^emg:(ok|no):{ID}$"))
async def emergency_decide(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    _, action, raw_id = (callback.data or "").split(":")
    allowed, shop_id = await review_scope(session, db_user, is_reseller_bot=is_reseller_bot,
                                          reseller_owner_id=reseller_owner_id, permissions=PERMISSIONS)
    if not allowed:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    actor = (db_user.username or str(db_user.telegram_id))[:64]
    try:
        if action == "ok":
            # This bot's settings are its own desk's, the same shop the scope check resolved.
            ui = await get_all_settings(session)
            row = await approve_emergency(session, int(raw_id), shop_id=shop_id, actor=actor, ui=ui)
        else:
            row = await reject_emergency(session, int(raw_id), shop_id=shop_id, actor=actor)
    except EmergencyError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    try:
        await callback.answer(STATUS_LABELS.get(row.status, row.status))
    except TelegramAPIError:
        # A slow panel outlives the tap; the decision is saved, so the customer still hears about it.
        logger.warning("emergency decision toast not shown request=%s", row.id, exc_info=True)
    await tell_customer(session, row)
    if row.status in (STATUS_APPLIED, STATUS_REJECTED):
        tapped = callback.message if isinstance(callback.message, Message) else None
        await remove_staff_cards(session, row, bot=callback.bot, tapped=tapped)
    elif callback.message:
        await safe_edit_text(callback.message, staff_outcome_text(row))
