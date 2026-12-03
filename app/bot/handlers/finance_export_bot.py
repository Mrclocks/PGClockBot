"""«📤 خروجی اکسل» under the bot's finance report: pick a dataset and a period; the file arrives in the chat.

Every step re-resolves the actor: the platform Owner (platform rows), or a shop operator holding
``finance_export`` and the dataset's own permission (their shop's rows only), the same rules as the web.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.cancellation_review import review_scope
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.finance_export import (
    DATASETS,
    DISPLAY_ZONE,
    PERIODS,
    export_rows,
    parse_export_request,
    period_dates,
    typed_row,
    xlsx_bytes,
)
from app.services.staff_audit import (
    ACTOR_PLATFORM_OWNER,
    ACTOR_SHOP_OWNER,
    StaffActor,
    add_staff_action,
)

logger = logging.getLogger(__name__)
router = Router(name="finance_export_bot")

EXPORT_PERM = "finance_export"
MENU = "fxp:m"


def export_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="📤 خروجی اکسل", callback_data=MENU)


async def _scope(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, ctx: dict,
                 dataset_perm: str | None = None) -> tuple[bool, int | None]:
    permissions = (EXPORT_PERM,) if dataset_perm is None else (EXPORT_PERM, dataset_perm)
    allowed, shop_id = await review_scope(session, db_user, permissions=permissions, **ctx)
    if not allowed:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
    return allowed, shop_id


def _ctx(is_reseller_bot: bool, reseller_owner_id: int | None) -> dict:
    return {"is_reseller_bot": is_reseller_bot, "reseller_owner_id": reseller_owner_id}


@router.callback_query(F.data == MENU)
async def export_menu(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
                      is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    allowed, shop_id = await _scope(callback, session, db_user, _ctx(is_reseller_bot, reseller_owner_id))
    if not allowed:
        return
    await callback.answer()
    rows = [[InlineKeyboardButton(text=d.title, callback_data=f"fxp:d:{d.key}")] for d in DATASETS.values()]
    rows.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data="res:reports:week" if shop_id else "adm:reports:week")])
    if callback.message:
        await safe_edit_text(callback.message, "📤 <b>خروجی اکسل</b>\nکدام داده؟",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.regexp(r"^fxp:d:[a-z]{1,16}$"))
async def export_period(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
                        is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    dataset = DATASETS.get((callback.data or "").rsplit(":", 1)[-1])
    if dataset is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    allowed, _ = await _scope(callback, session, db_user, _ctx(is_reseller_bot, reseller_owner_id), dataset.perm)
    if not allowed:
        return
    await callback.answer()
    rows = [[InlineKeyboardButton(text=label, callback_data=f"fxp:p:{dataset.key}:{key}")] for key, label in PERIODS.items()]
    rows.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data=MENU)])
    if callback.message:
        await safe_edit_text(callback.message, f"📤 <b>{dataset.title}</b>\nکدام بازه؟",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.regexp(r"^fxp:p:[a-z]{1,16}:(7|30|m|pm)$"))
async def export_send(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
                      is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    _, _, key, period = (callback.data or "").split(":")
    dataset = DATASETS.get(key)
    if dataset is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    allowed, shop_id = await _scope(callback, session, db_user, _ctx(is_reseller_bot, reseller_owner_id), dataset.perm)
    if not allowed:
        return
    start, end = period_dates(period, datetime.now(DISPLAY_ZONE).date())
    try:
        request = parse_export_request(dataset=key, start=start, end=end, file_format="xlsx", shop_id=shop_id)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer("در حال ساخت فایل…")
    rows = [typed_row(dataset.columns, row) async for row in export_rows(session, request)]
    content = await asyncio.to_thread(xlsx_bytes, dataset.title, dataset.columns, rows)
    actor = StaffActor(shop_id=shop_id, kind=ACTOR_SHOP_OWNER if shop_id else ACTOR_PLATFORM_OWNER,
                       user_id=int(db_user.id), label=(db_user.full_name or db_user.username or "ربات")[:128])
    add_staff_action(session, actor, action="finance_export", target_type="export", target_id=None,
                     amount=len(rows), reason=request.filename)
    await session.commit()
    if callback.message is None:
        return
    try:
        await callback.message.answer_document(
            BufferedInputFile(content, filename=request.filename),
            caption=f"📤 {dataset.title} · {PERIODS[period]} · {len(rows)} ردیف",
        )
    except TelegramAPIError:
        logger.warning("bot finance export could not be sent", exc_info=True)
        await callback.message.answer("ارسال فایل ممکن نشد؛ از وب پنل خروجی بگیرید.")
