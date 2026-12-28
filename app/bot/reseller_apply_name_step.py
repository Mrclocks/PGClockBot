"""The username step of a reseller application, between choosing a package and submitting it."""

from __future__ import annotations

import html

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.services.shop_usernames import load_shop_username_affixes, naming_hint

PLAN_KEY = "resapply_plan_id"
NAME_KEY = "resapply_username"
AUTO_PREFIX = "resapply:nm:auto:"
CONFIRM_PREFIX = "resapply:nm:ok:"
STEP_GONE = "این مرحله تمام شده — دوباره «ثبت درخواست» را بزنید"


class ResellerApplyNameStates(StatesGroup):
    name = State()


def auto_name_button(plan_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text="🎲 نام خودکار", callback_data=f"{AUTO_PREFIX}{int(plan_id)}")


def name_step_keyboard(ui: dict[str, str], plan_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [auto_name_button(plan_id)],
            [kb.back_button(ui, f"resapply:plan:{int(plan_id)}")],
        ]
    )


async def step_plan_id(state: FSMContext) -> int | None:
    """The package whose name question is open; None when the step is over."""
    if await state.get_state() != ResellerApplyNameStates.name.state:
        return None
    value = (await state.get_data()).get(PLAN_KEY)
    return int(value) if value is not None else None


async def chosen_username(callback: CallbackQuery, state: FSMContext) -> tuple[int, str | None] | None:
    """The package and the confirmed name (None: automatic) of a tap that ends the step; None when it is over."""
    data = str(callback.data)
    is_typed = data.startswith(CONFIRM_PREFIX)
    plan_id = await step_plan_id(state)
    name = (await state.get_data()).get(NAME_KEY) if is_typed else None
    if plan_id is None or data.rsplit(":", 1)[-1] != str(plan_id) or (is_typed and not name):
        await callback.answer(STEP_GONE, show_alert=True)
        return None
    return plan_id, name


async def ask_requested_username(
    message: Message, state: FSMContext, session: AsyncSession, *, plan_id: int, ui: dict[str, str],
    title: str = "نام کاربری نمایندگی", used_for: str = "وب‌پنل و پاسارگارد",
) -> None:
    """Ask for the shop username; the next text message is read as the name. ``used_for``: where it signs in."""
    affixes = await load_shop_username_affixes(session)
    await state.set_state(ResellerApplyNameStates.name)
    await state.update_data(**{PLAN_KEY: int(plan_id), NAME_KEY: None})
    await message.answer(
        f"🪪 <b>{title}</b>\n"
        f"نام کاربری دلخواه خود را بفرستید؛ همان یوزر ورود به {used_for} می‌شود.\n"
        f"<i>{html.escape(naming_hint(affixes))}</i>\n"
        "یا «🎲 نام خودکار» را بزنید.",
        reply_markup=name_step_keyboard(ui, plan_id),
    )
