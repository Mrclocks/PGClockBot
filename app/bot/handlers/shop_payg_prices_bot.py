"""Owner screen for one representative's own PAYG prices, opened from its card."""

from __future__ import annotations

import html
import re
from dataclasses import replace

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import is_platform_admin, require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.keyboards import back_button
from app.bot.nav_input import QuickAnswer, ask_text, finish_text_step, try_legacy_cancel
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerProfile
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.redact import user_safe_error
from app.services.shop_payg_price_notice import notify_price_change
from app.services.shop_payg_prices import (
    PRICE_LABELS,
    ShopPrices,
    assert_may_have_prices,
    checked_price,
    package_rates,
    price_history,
    priced_fields,
    set_shop_prices,
    shop_prices,
)

router = Router(name="shop_payg_prices_bot")

FIELD_CODES = {"g": "price_per_gb", "u": "user_price", "n": "unlimited_price"}
CODE_OF = {name: code for code, name in FIELD_CODES.items()}
PRICES_OPEN = re.compile(r"^adm:resellers:rate:(\d{1,9})\Z")
PRICE_ASK = re.compile(r"^adm:resellers:rate:([gun]):(\d{1,9})\Z")
# The button's typed form; ``-`` cannot be a price.
PACKAGE_ANSWER = QuickAnswer("↩️ قیمت بسته", "-")
HISTORY_SHOWN = 3


class ShopPriceStates(StatesGroup):
    waiting_price = State()


async def _profile(session: AsyncSession, user_id: int) -> ResellerProfile:
    """The representative, when it may have its own prices; raises ``ValueError`` (safe to show)."""
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(user_id)))
    if profile is None:
        raise ValueError("نماینده یافت نشد")
    assert_may_have_prices(profile)
    return profile


async def prices_screen(session: AsyncSession, profile: ResellerProfile) -> tuple[str, InlineKeyboardMarkup]:
    shop_id = int(profile.user_id)
    package = await package_rates(session, profile)
    own = await shop_prices(session, shop_id)
    lines = ["💱 <b>نرخ اختصاصی نماینده</b>", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for name in priced_fields(package):
        value, usual = getattr(own, name), getattr(package, name)
        usual_text = "ممنوع" if usual is None else format_toman(int(usual))
        lines.append(
            f"{PRICE_LABELS[name]}: قیمت بسته ({usual_text})" if value is None
            else f"{PRICE_LABELS[name]}: <b>{format_toman(value)}</b> (بسته: {usual_text})"
        )
        rows.append([InlineKeyboardButton(
            text=f"✏️ {PRICE_LABELS[name]}", callback_data=f"adm:resellers:rate:{CODE_OF[name]}:{shop_id}"
        )])
    if package.bills_usage:
        lines += ["", "نرخ تازه از نوبت بعدی حساب مصرف اعمال می‌شود؛ مصرف قبلی با نرخ قبلی است."]
    history = (await price_history(session, shop_id))[:HISTORY_SHOWN]
    if history:
        lines += ["", "تغییرهای اخیر:"]
        lines += [f"• {html.escape(change.text)} · {html.escape(change.changed_by)}" for change in history]
    rows.append([back_button(None, f"adm:resellers:view:{shop_id}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.regexp(PRICES_OPEN.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def open_prices(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    match = PRICES_OPEN.match(callback.data or "")
    if not is_platform_admin(db_user) or match is None:
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    try:
        text, markup = await prices_screen(session, await _profile(session, int(match.group(1))))
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await state.set_state(None)
    await callback.answer()
    if callback.message is not None:
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(PRICE_ASK.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def ask_price(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    match = PRICE_ASK.match(callback.data or "")
    if not is_platform_admin(db_user) or match is None:
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    name = FIELD_CODES[match.group(1)]
    try:
        profile = await _profile(session, int(match.group(2)))
        if name not in priced_fields(await package_rates(session, profile)):
            raise ValueError("بستهٔ این نماینده این مورد را حساب نمی‌کند")
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await state.update_data(shop_price_user_id=int(profile.user_id), shop_price_field=name)
    await callback.answer()
    await ask_text(
        callback,
        state,
        prompt=f"💱 قیمت {PRICE_LABELS[name]} برای این نماینده\n\nمبلغ را به تومان بفرستید، یا «قیمت بسته» را بزنید.",
        cancel_code="adm_res",
        return_to=f"adm:resellers:rate:{int(profile.user_id)}",
        fsm_state=ShopPriceStates.waiting_price,
        edit=True,
        quick=(PACKAGE_ANSWER,),
    )


@router.message(ShopPriceStates.waiting_price)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def save_price(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if not is_platform_admin(db_user):
        await state.clear()
        return
    if kb.is_cancel_text(message.text):
        if await try_legacy_cancel(message, state, session, db_user):
            return
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    data = await state.get_data()
    name = str(data.get("shop_price_field") or "")
    typed = str(message.text or "").strip()
    try:
        if name not in PRICE_LABELS:
            raise ValueError("این فرم دیگر باز نیست؛ دوباره از کارت نماینده شروع کنید")
        if not typed:
            raise ValueError("مبلغ را با عدد بفرستید")
        profile = await _profile(session, int(data.get("shop_price_user_id") or 0))
        value = None if typed == PACKAGE_ANSWER.value else checked_price(typed, PRICE_LABELS[name])
        current: ShopPrices = await shop_prices(session, int(profile.user_id))
        changed = await set_shop_prices(
            session, profile, replace(current, **{name: value}), actor=f"tg:{db_user.telegram_id}"
        )
    except ValueError as exc:
        await rollback_quiet(session)
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    if changed:
        await notify_price_change(session, profile)
    text, markup = await prices_screen(session, profile)
    await finish_text_step(message, state, text=f"✅ ذخیره شد.\n\n{text}", inline=markup)
