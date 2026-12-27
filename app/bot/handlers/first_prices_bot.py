"""Own PAYG prices while someone becomes a representative: beside the username step, or while approving a request.

The typed prices wait in the conversation; they are saved in the transaction that makes the representative.
"""

from __future__ import annotations

import html
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import is_platform_admin, require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.handlers.admin import approve_resapp
from app.bot.handlers.make_reseller_plan import PRICES_CALLBACK, PRICES_KEY, MakeResellerPlan, show_naming
from app.bot.handlers.shop_payg_prices_bot import CODE_OF, FIELD_CODES, PACKAGE_ANSWER
from app.bot.nav_input import ask_text, finish_text_step, try_legacy_cancel
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerPlan
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_toman
from app.services.payg_pricing import rates_from_plan
from app.services.redact import user_safe_error
from app.services.reseller_plan_payg import is_payg_plan
from app.services.resellers import get_application
from app.services.shop_payg_prices import PRICE_LABELS, checked_price, first_prices, priced_fields

router = Router(name="first_prices_bot")

APPROVE_OPEN = re.compile(r"^adm:resapp:rate:(\d{1,9})\Z")
FIELD_ASK = re.compile(r"^fprice:([gun])\Z")
SCREEN = "fprice:open"
APPROVE = "fprice:ok"
BACK_TO_NAMING = "fprice:name"
APP_KEY = "first_prices_app"
FIELD_KEY = "first_prices_field"
FORM_GONE = "این فرم دیگر باز نیست؛ دوباره از اول شروع کنید"


class FirstPriceStates(StatesGroup):
    choosing = State()
    typing = State()


async def _open_plan(session: AsyncSession, data: dict) -> ResellerPlan:
    """The package the prices are for; raises ``ValueError`` (safe to show) once the form is over."""
    app_id = int(data.get(APP_KEY) or 0)
    if app_id:
        application = await get_application(session, app_id)
        plan = application.plan if application is not None else None
    else:
        plan = await session.get(ResellerPlan, int(data.get("mkres_plan_id") or 0))
    if plan is None or not is_payg_plan(plan):
        raise ValueError(FORM_GONE)
    return plan


def first_prices_screen(plan: ResellerPlan, data: dict) -> tuple[str, InlineKeyboardMarkup]:
    typed = data.get(PRICES_KEY) or {}
    rates = rates_from_plan(plan)
    app_id = int(data.get(APP_KEY) or 0)
    lines = ["💱 <b>نرخ اختصاصی</b>", f"بسته: {html.escape(str(plan.name or ''))}", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for name in priced_fields(rates):
        usual = getattr(rates, name)
        usual_text = "ممنوع" if usual is None else format_toman(int(usual))
        own = typed.get(name)
        lines.append(
            f"{PRICE_LABELS[name]}: <b>{format_toman(int(own))}</b> (بسته: {usual_text})" if own
            else f"{PRICE_LABELS[name]}: قیمت بسته ({usual_text})"
        )
        rows.append([InlineKeyboardButton(text=f"✏️ {PRICE_LABELS[name]}", callback_data=f"fprice:{CODE_OF[name]}")])
    if app_id:
        rows.append([InlineKeyboardButton(text="✅ تأیید با این نرخ", callback_data=APPROVE, style="success")])
        rows.append([kb.back_button(None, f"adm:resapp:view:{app_id}")])
    else:
        rows.append([InlineKeyboardButton(text="ادامه: نام کاربری", callback_data=BACK_TO_NAMING, style="primary")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    try:
        text, markup = first_prices_screen(await _open_plan(session, data), data)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await state.set_state(FirstPriceStates.choosing)
    await callback.answer()
    if callback.message is not None:
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def _refused(callback: CallbackQuery, db_user: BotUser) -> bool:
    if is_platform_admin(db_user):
        return False
    await callback.answer(feedback.NOT_ADMIN, show_alert=True)
    return True


@router.callback_query(MakeResellerPlan.naming, F.data == PRICES_CALLBACK)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def open_for_new(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if await _refused(callback, db_user):
        return
    await state.update_data(**{APP_KEY: 0})
    await _show(callback, state, session)


@router.callback_query(F.data.regexp(APPROVE_OPEN.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def open_for_request(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    match = APPROVE_OPEN.match(callback.data or "")
    if match is None or await _refused(callback, db_user):
        return
    await state.update_data(**{APP_KEY: int(match.group(1)), PRICES_KEY: {}})
    await _show(callback, state, session)


@router.callback_query(F.data == SCREEN)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def reopen(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if not await _refused(callback, db_user):
        await _show(callback, state, session)


@router.callback_query(FirstPriceStates.choosing, F.data.regexp(FIELD_ASK.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def ask_first_price(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    match = FIELD_ASK.match(callback.data or "")
    if match is None or await _refused(callback, db_user):
        return
    name = FIELD_CODES[match.group(1)]
    await state.update_data(**{FIELD_KEY: name})
    await callback.answer()
    await ask_text(
        callback, state,
        prompt=f"💱 قیمت {PRICE_LABELS[name]}\n\nمبلغ را به تومان بفرستید، یا «قیمت بسته» را بزنید.",
        cancel_code="adm_res", return_to=SCREEN, fsm_state=FirstPriceStates.typing, edit=True, quick=(PACKAGE_ANSWER,),
    )


@router.message(FirstPriceStates.typing)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def keep_first_price(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if not is_platform_admin(db_user):
        await state.clear()
        return
    if kb.is_cancel_text(message.text) and await try_legacy_cancel(message, state, session, db_user):
        return
    data = await state.get_data()
    name, typed = str(data.get(FIELD_KEY) or ""), str(message.text or "").strip()
    try:
        if name not in PRICE_LABELS:
            raise ValueError(FORM_GONE)
        if not typed:
            raise ValueError("مبلغ را با عدد بفرستید")
        value = None if typed == PACKAGE_ANSWER.value else checked_price(typed, PRICE_LABELS[name])
        plan = await _open_plan(session, data)
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    kept = {key: price for key, price in {**(data.get(PRICES_KEY) or {}), name: value}.items() if price is not None}
    await state.update_data(**{PRICES_KEY: kept})
    text, markup = first_prices_screen(plan, {**data, PRICES_KEY: kept})
    await finish_text_step(message, state, text=text, inline=markup)
    await state.set_state(FirstPriceStates.choosing)


@router.callback_query(FirstPriceStates.choosing, F.data == BACK_TO_NAMING)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def back_to_naming(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if await _refused(callback, db_user):
        return
    await callback.answer()
    if callback.message is not None:
        await show_naming(callback.message, state, session)


@router.callback_query(FirstPriceStates.choosing, F.data == APPROVE)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def approve_with_prices(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if await _refused(callback, db_user):
        return
    data = await state.get_data()
    try:
        plan = await _open_plan(session, data)
        first = first_prices(plan, data.get(PRICES_KEY) or {}, actor=f"tg:{db_user.telegram_id}")
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    app_id = int(data.get(APP_KEY) or 0)
    if not app_id:
        await callback.answer(FORM_GONE, show_alert=True)
        return
    await state.clear()
    await approve_resapp(callback, session, db_user, app_id, first_prices=first)
