"""Owner bot: a reseller package's PasarGuard switches and PAYG options.

Opened from the package screen of ``admin_plans``; every change goes through
``reseller_plan_payg`` so the bot and the web form save the same validated values.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.services.users import get_all_settings
from app.bot.auth import is_platform_admin, require_bot_owner_handler
from app.bot.nav_input import QuickAnswer, ask_text, finish_text_step
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerPlan
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_number, format_toman
from app.services.package_children import ANY_NUMBER, package_children_limit, package_fits_children, package_lets_children
from app.services.payg_pricing import BASIS_TRAFFIC, BASIS_USER, BASIS_USER_TRAFFIC
from app.services.reseller_plan_payg import (
    PlanFlag,
    PlanNumber,
    is_payg_plan,
    parse_plan_number,
    set_plan_basis,
    set_plan_number,
    toggle_plan_flag,
)

router = Router(name="admin_resplan_payg")

PREFIX = "adm:rpg"
BASIS_LABELS = {BASIS_TRAFFIC: "حجم", BASIS_USER: "کاربر", BASIS_USER_TRAFFIC: "کاربر + حجم"}
NUMBER_PROMPTS = {
    PlanNumber.USER: "قیمت هر کاربر را به تومان بفرستید.",
    PlanNumber.UNLIMITED: "قیمت کاربر نامحدود را به تومان بفرستید، یا «🚫 ممنوع» را بزنید تا کاربر نامحدود ساخته نشود.",
    PlanNumber.MAX_CHILDREN: "هر نمایندهٔ این پلن حداکثر چند زیرمجموعه بسازد؟ عدد بفرستید یا «♾ نامحدود» را بزنید.",
}
NEW_ONLY_NOTE = "محدودیت گروه فقط روی نماینده‌های تازه است؛ اجازه و تعداد زیرمجموعه روی همهٔ نماینده‌های این پلن اثر دارد."
# «-» is what ``parse_plan_number`` reads as «not allowed».
NUMBER_QUICK = {PlanNumber.UNLIMITED: (QuickAnswer("🚫 ممنوع", "-"),),
                PlanNumber.MAX_CHILDREN: (QuickAnswer("♾ نامحدود", str(ANY_NUMBER)),)}


class PlanPriceInput(StatesGroup):
    value = State()


def _mark(on: bool) -> str:
    return "✅ " if on else "⬜️ "


def screen_text(plan: ResellerPlan) -> str:
    lines = [f"💳 <b>پلن مصرفی و دسترسی پاسارگارد</b>\nپلن: {html.escape(str(plan.name or ''))}"]
    lines.append(NEW_ONLY_NOTE)
    if is_payg_plan(plan):
        unlimited = plan.payg_unlimited_price
        lines += [
            f"مبنای هزینه: {BASIS_LABELS.get(str(plan.payg_basis or BASIS_TRAFFIC), 'حجم')}",
            f"قیمت هر کاربر: {format_toman(int(plan.payg_user_price or 0))}",
            "کاربر نامحدود: " + ("ممنوع" if unlimited is None else format_toman(int(unlimited))),
            "تغییرها فقط روی هزینه‌های بعدی اثر دارند.",
        ]
    return "\n".join(lines)


def screen_keyboard(plan: ResellerPlan, ui: dict[str, str]) -> InlineKeyboardMarkup:
    pid = int(plan.id)
    access = plan.allow_pg_panel_access is not False
    login = access and plan.pg_login_allowed is not False
    rows = [[InlineKeyboardButton(text=_mark(access) + "صفحه‌های پاسارگارد در پنل ما", callback_data=f"{PREFIX}:f:acc:{pid}")]]
    if access:
        rows.append([
            InlineKeyboardButton(text=_mark(login) + "ورود به خود پاسارگارد", callback_data=f"{PREFIX}:f:lgn:{pid}")
        ])
    rows.append([
        InlineKeyboardButton(text=_mark(plan.limit_to_groups is True) + "محدود به گروه‌های همین پلن", callback_data=f"{PREFIX}:f:grp:{pid}")
    ])
    if package_fits_children(plan):
        rows.append([
            InlineKeyboardButton(text=_mark(plan.can_create_children is True) + "ساخت زیرمجموعه", callback_data=f"{PREFIX}:f:kid:{pid}")
        ])
    if package_lets_children(plan):
        limit = package_children_limit(plan)
        rows.append([InlineKeyboardButton(
            text=f"✏️ حداکثر زیرمجموعه: {format_number(limit) if limit else 'نامحدود'}",
            callback_data=f"{PREFIX}:p:kids:{pid}",
        )])
    if is_payg_plan(plan):
        basis = str(plan.payg_basis or BASIS_TRAFFIC)
        rows.append([
            InlineKeyboardButton(text=("🔘 " if basis == code else "") + label, callback_data=f"{PREFIX}:b:{code}:{pid}")
            for code, label in BASIS_LABELS.items()
        ])
        rows += [
            [InlineKeyboardButton(text=_mark(plan.payg_charge_upfront is True) + "کسر حجم همان لحظهٔ ساخت",
                                  callback_data=f"{PREFIX}:f:up:{pid}")],
            [InlineKeyboardButton(text=_mark(plan.payg_user_price_per_30d is True) + "قیمت کاربر به ازای هر ۳۰ روز",
                                  callback_data=f"{PREFIX}:f:p30:{pid}")],
            [InlineKeyboardButton(text="✏️ قیمت هر کاربر", callback_data=f"{PREFIX}:p:user:{pid}")],
            [InlineKeyboardButton(text="✏️ قیمت کاربر نامحدود", callback_data=f"{PREFIX}:p:unl:{pid}")],
        ]
    rows.append([kb.back_button(ui, f"adm:resplan:view:{pid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(callback: CallbackQuery, session: AsyncSession, plan: ResellerPlan) -> None:
    if callback.message:
        markup = screen_keyboard(plan, await get_all_settings(session))
        await safe_edit_text(callback.message, screen_text(plan), reply_markup=markup)


async def _guard(callback: CallbackQuery, db_user: BotUser) -> bool:
    if is_platform_admin(db_user):
        return True
    await callback.answer(feedback.NOT_ADMIN, show_alert=True)
    return False


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d+$"))
@require_bot_owner_handler
async def payg_screen(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if not await _guard(callback, db_user):
        return
    plan = await session.get(ResellerPlan, int(callback.data.rsplit(":", 1)[-1]))
    if plan is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await _show(callback, session, plan)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:f:(acc|lgn|grp|kid|up|p30):\d+$"))
@require_bot_owner_handler
async def payg_flag(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if not await _guard(callback, db_user):
        return
    _, _, _, flag, pid = callback.data.split(":")
    try:
        plan = await toggle_plan_flag(session, int(pid), PlanFlag(flag))
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer(feedback.UPDATED)
    await _show(callback, session, plan)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:b:(traffic|user|user_traffic):\d+$"))
@require_bot_owner_handler
async def payg_basis(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if not await _guard(callback, db_user):
        return
    _, _, _, basis, pid = callback.data.split(":")
    try:
        plan = await set_plan_basis(session, int(pid), basis)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer(feedback.UPDATED)
    await _show(callback, session, plan)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:p:(user|unl|kids):\d+$"))
@require_bot_owner_handler
async def payg_price_ask(callback: CallbackQuery, state: FSMContext, db_user: BotUser) -> None:
    if not await _guard(callback, db_user):
        return
    _, _, _, price, pid = callback.data.split(":")
    await state.update_data(rpg_plan_id=int(pid), rpg_price=price)
    await callback.answer()
    await ask_text(
        callback,
        state,
        prompt=NUMBER_PROMPTS[PlanNumber(price)],
        cancel_code="adm_pln",
        fsm_state=PlanPriceInput.value,
        return_to=f"{PREFIX}:{pid}",
        edit=True,
        quick=NUMBER_QUICK.get(PlanNumber(price), ()),
    )


@router.message(PlanPriceInput.value)
@require_bot_owner_handler
async def payg_price_save(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if not is_platform_admin(db_user):
        await state.clear()
        return
    data = await state.get_data()
    price = PlanNumber(str(data.get("rpg_price")))
    try:
        plan = await set_plan_number(session, int(data.get("rpg_plan_id") or 0), price,
                                    parse_plan_number(message.text, price))
    except ValueError as exc:
        await message.answer(html.escape(str(exc)))
        return
    markup = screen_keyboard(plan, await get_all_settings(session))
    await finish_text_step(message, state, text=screen_text(plan), inline=markup)
    await state.clear()
