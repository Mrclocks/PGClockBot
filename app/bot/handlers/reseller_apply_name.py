"""Answers to the username step of a reseller application.

A typed name is checked and shown in its final form (with the main admin's prefix and
suffix) for confirmation; «🎲 نام خودکار» submits without one. Either way the
application itself is opened by ``submit_reseller_application``.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.reseller import resapply_plan, submit_reseller_application
from app.bot.menu_nav import restore_main_reply
from app.bot.reseller_apply_name_step import (
    AUTO_PREFIX,
    CONFIRM_PREFIX,
    NAME_KEY,
    PLAN_KEY,
    ResellerApplyNameStates,
    auto_name_button,
)
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.redact import user_safe_error
from app.services.shop_usernames import load_shop_username_affixes, preview_shop_username

router = Router(name="reseller_apply_name")

STEP_GONE = "این مرحله تمام شده — دوباره «ثبت درخواست» را بزنید"


def _plan_id_from(data: str | None, prefix: str) -> int | None:
    raw = (data or "").removeprefix(prefix)
    return int(raw) if raw.isdigit() else None


async def _step_plan_id(state: FSMContext) -> int | None:
    if await state.get_state() != ResellerApplyNameStates.name.state:
        return None
    value = (await state.get_data()).get(PLAN_KEY)
    return int(value) if value is not None else None


@router.message(ResellerApplyNameStates.name)
async def requested_username_entered(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    plan_id = await _step_plan_id(state)
    if kb.is_cancel_text(message.text) or plan_id is None:
        await state.clear()
        await restore_main_reply(
            message, session, db_user, text=feedback.CANCELLED, state=state,
            is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
        )
        return
    try:
        final = preview_shop_username(message.text or "", await load_shop_username_affixes(session))
    except ValueError as exc:
        # Stay in this step so the next message is read as a new name.
        await message.answer(html.escape(user_safe_error(exc)))
        return
    await state.update_data(**{NAME_KEY: final})
    await message.answer(
        f"نام کاربری شما: <code>{html.escape(final)}</code>\n"
        "اگر درست است «ثبت درخواست» را بزنید؛ برای تغییر، نام دیگری بفرستید.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ ثبت درخواست", callback_data=f"{CONFIRM_PREFIX}{plan_id}")],
            [auto_name_button(plan_id)],
        ]),
    )


async def _submit(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    *,
    prefix: str,
    use_typed_name: bool,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    plan_id = await _step_plan_id(state)
    if plan_id is None or plan_id != _plan_id_from(callback.data, prefix):
        await callback.answer(STEP_GONE, show_alert=True)
        return
    name = (await state.get_data()).get(NAME_KEY) if use_typed_name else None
    if use_typed_name and not name:
        await callback.answer(STEP_GONE, show_alert=True)
        return
    submitted = await submit_reseller_application(
        callback, session, db_user, state,
        plan_id=plan_id, requested_username=name,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
    if submitted and await state.get_state() == ResellerApplyNameStates.name.state:
        # A paid package moves on to checkout, which sets its own state.
        await state.set_state(None)


@router.callback_query(F.data.startswith(CONFIRM_PREFIX))
async def requested_username_confirmed(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    await _submit(
        callback, state, session, db_user, prefix=CONFIRM_PREFIX, use_typed_name=True,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(F.data.startswith(AUTO_PREFIX))
async def automatic_username_chosen(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    await _submit(
        callback, state, session, db_user, prefix=AUTO_PREFIX, use_typed_name=False,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(ResellerApplyNameStates.name, F.data.startswith("resapply:plan:"))
async def leave_username_step(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    """Back to the package: the next text must not be read as a name any more."""
    await state.set_state(None)
    await resapply_plan(
        callback, session, db_user,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
