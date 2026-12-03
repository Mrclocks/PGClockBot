"""«پشتیبان‌ها › پاسخ‌های آماده / دسته‌های تیکت» in the owner and shop bots: list, delete and add.

The desk is re-resolved on every step (the platform Owner, or a shop operator with ``shop_settings``),
like the web support settings; a reply id in a callback is only a lookup key inside that desk.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.cancellation_review import review_scope
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.ticket_canned import VARIABLES_HELP, add_canned, delete_canned, list_canned
from app.services.ticket_categories import CategoryError, add_category, delete_category, list_categories

router = Router(name="ticket_canned_bot")

PERMISSIONS = ("shop_settings",)
LIST = "cnd:l"


class CannedStates(StatesGroup):
    title = State()
    body = State()
    category = State()


async def _desk(event, session: AsyncSession, db_user: BotUser, ctx: dict) -> tuple[bool, int | None]:
    return await review_scope(session, db_user, permissions=PERMISSIONS, **ctx)


def _back(shop_id: int | None) -> str:
    return "res:st:sec:support" if shop_id else "adm:st:sec:support"


async def _show_list(target: Message, session: AsyncSession, shop_id: int | None, *, edit: bool) -> None:
    replies = await list_canned(session, shop_id)
    rows = [[InlineKeyboardButton(text=f"🗑 {r.title}"[:40], callback_data=f"cnd:d:{r.id}")] for r in replies]
    rows.append([InlineKeyboardButton(text="➕ افزودن پاسخ آماده", callback_data="cnd:a")])
    rows.append([kb.back_button(None, _back(shop_id))])
    text = ("📋 <b>پاسخ‌های آماده</b>\n" + ("برای حذف روی هر مورد بزنید." if replies else "هنوز پاسخ آماده‌ای ندارید.")
            + f"\nمتغیرها: {html.escape(VARIABLES_HELP)}")
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit:
        await safe_edit_text(target, text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)


def _ctx(is_reseller_bot: bool, reseller_owner_id: int | None) -> dict:
    return {"is_reseller_bot": is_reseller_bot, "reseller_owner_id": reseller_owner_id}


@router.callback_query(F.data.regexp(r"^cnd:(l|a|d:\d{1,12})$"))
async def canned_action(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    allowed, shop_id = await _desk(callback, session, db_user, _ctx(is_reseller_bot, reseller_owner_id))
    if not allowed:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    data = callback.data or ""
    if data.startswith("cnd:d:"):
        await delete_canned(session, shop_id, int(data.rsplit(":", 1)[-1]))
        await callback.answer("حذف شد")
    elif data == "cnd:a":
        await callback.answer()
        await state.set_state(CannedStates.title)
        if callback.message:
            await callback.message.answer("عنوان کوتاه پاسخ را بنویسید (حداکثر ۴۰ حرف):")
        return
    else:
        await callback.answer()
    if callback.message:
        await _show_list(callback.message, session, shop_id, edit=True)


@router.message(CannedStates.title)
async def canned_title(message: Message, state: FSMContext) -> None:
    title = (message.text or "").strip()
    if not title or kb.is_cancel_text(message.text):
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    await state.update_data(canned_title=title[:40])
    await state.set_state(CannedStates.body)
    await message.answer(f"متن پاسخ را بنویسید. متغیرها: {html.escape(VARIABLES_HELP)}")


@router.message(CannedStates.body)
async def canned_body(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    if kb.is_cancel_text(message.text):
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    allowed, shop_id = await _desk(message, session, db_user, _ctx(is_reseller_bot, reseller_owner_id))
    if not allowed:
        await state.clear()
        await message.answer(feedback.NO_ACCESS)
        return
    data = await state.get_data()
    try:
        await add_canned(session, shop_id, title=data.get("canned_title"), body=message.text)
    except ValueError as exc:
        await message.answer(html.escape(str(exc)))
        return
    await state.clear()
    await _show_list(message, session, shop_id, edit=False)


async def _show_categories(target: Message, session: AsyncSession, shop_id: int | None, *, edit: bool) -> None:
    categories = await list_categories(session, shop_id)
    rows = [[InlineKeyboardButton(text=f"🗑 {c.title}"[:40], callback_data=f"tcat:d:{c.id}")] for c in categories]
    rows.append([InlineKeyboardButton(text="➕ افزودن دسته", callback_data="tcat:a")])
    rows.append([kb.back_button(None, _back(shop_id))])
    text = "🗂 <b>دسته‌های تیکت</b>\n" + (
        "مشتری موقع ساخت تیکت یکی را انتخاب می‌کند. برای حذف روی هر مورد بزنید." if categories
        else "بدون دسته، مشتری مستقیم موضوع تیکت را می‌نویسد."
    )
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit:
        await safe_edit_text(target, text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^tcat:(l|a|d:\d{1,12})$"))
async def category_action(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    allowed, shop_id = await _desk(callback, session, db_user, _ctx(is_reseller_bot, reseller_owner_id))
    if not allowed:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    data = callback.data or ""
    if data == "tcat:a":
        await callback.answer()
        await state.set_state(CannedStates.category)
        if callback.message:
            await callback.message.answer("نام دسته را بنویسید (حداکثر ۳۰ حرف):")
        return
    if data.startswith("tcat:d:"):
        await delete_category(session, shop_id, int(data.rsplit(":", 1)[-1]))
        await callback.answer("حذف شد")
    else:
        await callback.answer()
    if callback.message:
        await _show_categories(callback.message, session, shop_id, edit=True)


@router.message(CannedStates.category)
async def category_title(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    if kb.is_cancel_text(message.text):
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    allowed, shop_id = await _desk(message, session, db_user, _ctx(is_reseller_bot, reseller_owner_id))
    if not allowed:
        await state.clear()
        await message.answer(feedback.NO_ACCESS)
        return
    try:
        await add_category(session, shop_id, message.text)
    except CategoryError as exc:
        await message.answer(html.escape(str(exc)))
        return
    await state.clear()
    await _show_categories(message, session, shop_id, edit=False)
