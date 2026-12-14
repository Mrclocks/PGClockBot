"""The username step of a reseller application, between choosing a package and submitting it."""

from __future__ import annotations

import html

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.services.shop_usernames import load_shop_username_affixes, naming_hint

PLAN_KEY = "resapply_plan_id"
NAME_KEY = "resapply_username"
AUTO_PREFIX = "resapply:nm:auto:"
CONFIRM_PREFIX = "resapply:nm:ok:"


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


async def ask_requested_username(
    message: Message, state: FSMContext, session: AsyncSession, *, plan_id: int, ui: dict[str, str]
) -> None:
    """Ask for the shop username; the next text message is read as the name."""
    affixes = await load_shop_username_affixes(session)
    await state.set_state(ResellerApplyNameStates.name)
    await state.update_data(**{PLAN_KEY: int(plan_id), NAME_KEY: None})
    await message.answer(
        "🪪 <b>نام کاربری نمایندگی</b>\n"
        "نام کاربری دلخواه خود را بفرستید؛ همان یوزر ورود به وب‌پنل و پاسارگارد می‌شود.\n"
        f"<i>{html.escape(naming_hint(affixes))}</i>\n"
        "یا «🎲 نام خودکار» را بزنید.",
        reply_markup=name_step_keyboard(ui, plan_id),
    )
