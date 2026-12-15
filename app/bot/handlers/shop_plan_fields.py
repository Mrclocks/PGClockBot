"""Shop bot: the name, price, period, volume and display order of one of the shop's own plans.

The plan card (``reseller_plans``) shows one button per field; each asks for the new value,
saves it through ``plan_basic_fields`` for this shop only, and reopens the card.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.nav_input import PROMPT_MSG_ID, ask_text, delete_user_message, try_legacy_cancel, with_cancel_row
from app.bot.screen_replay import replay_screen
from app.db.models import BotUser, Plan, ResellerProfile
from app.services import bot_feedback_texts as feedback
from app.services.plan_basic_fields import BASIC_FIELDS, set_basic_field
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm

router = Router(name="shop_plan_fields")

CALLBACK_PREFIX = "res:plan:f:"
CANCEL_CODE = "rs_pln"
PLAN_ID_KEY = "shop_plan_field_plan_id"
FIELD_KEY = "shop_plan_field_code"


class ShopPlanFieldStates(StatesGroup):
    value = State()


def shop_quota_staff(profile: ResellerProfile) -> dict:
    """The shop's PasarGuard admin, as delivery checks role limits for it."""
    return {
        "role": "reseller",
        "bot_user_id": int(profile.user_id),
        "pg_admin_username": profile.pg_admin_username,
        "pg_role_id": profile.pg_role_id,
    }


def plan_card_view(plan_id: int) -> str:
    return f"res:plan:view:{int(plan_id)}"


def basic_field_rows(plan: Plan) -> list[list[InlineKeyboardButton]]:
    """The plan card's field buttons, two per row."""
    buttons = [
        InlineKeyboardButton(text=field.label, callback_data=f"{CALLBACK_PREFIX}{code}:{int(plan.id)}")
        for code, field in BASIC_FIELDS.items()
    ]
    return [buttons[index:index + 2] for index in range(0, len(buttons), 2)]


async def _shop_plan(
    session: AsyncSession, db_user: BotUser, plan_id: int, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> tuple[Plan | None, ResellerProfile | None, str | None]:
    """(plan, shop, refusal): the plan only when it belongs to the shop the person may manage plans of."""
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or profile is None:
        return None, None, feedback.NOT_RESELLER
    if not has_bot_perm(profile, "plans"):
        return None, None, feedback.NO_ACCESS
    plan = await session.get(Plan, int(plan_id)) if plan_id else None
    if plan is None or plan.owner_reseller_id != owner_id or plan.is_trial:
        return None, None, feedback.NOT_FOUND
    return plan, profile, None


def _parse_callback(data: str | None) -> tuple[str, int] | None:
    parts = (data or "").removeprefix(CALLBACK_PREFIX).split(":")
    if len(parts) != 2 or parts[0] not in BASIC_FIELDS or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1])


@router.callback_query(F.data.startswith(CALLBACK_PREFIX))
async def field_ask(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    parsed = _parse_callback(callback.data)
    if parsed is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    code, plan_id = parsed
    plan, _profile, refusal = await _shop_plan(
        session, db_user, plan_id, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if plan is None:
        await callback.answer(refusal, show_alert=True)
        return
    await callback.answer()
    await state.update_data(**{PLAN_ID_KEY: plan_id, FIELD_KEY: code})
    await ask_text(
        callback,
        state,
        prompt=BASIC_FIELDS[code].prompt,
        cancel_code=CANCEL_CODE,
        return_to=plan_card_view(plan_id),
        fsm_state=ShopPlanFieldStates.value,
        edit=True,
    )


async def _show_card(message: Message, state: FSMContext, plan_id: int) -> None:
    """Reopen the plan card in the prompt's place, or offer the way back when that fails."""
    prompt_id = (await state.get_data()).get(PROMPT_MSG_ID)
    await state.set_state(None)
    await state.update_data(**{PLAN_ID_KEY: None, FIELD_KEY: None, PROMPT_MSG_ID: None})
    if message.from_user is not None and await replay_screen(
        message.bot, user=message.from_user, chat_id=int(message.chat.id),
        data=plan_card_view(plan_id), message_id=int(prompt_id) if prompt_id else None,
    ):
        await delete_user_message(message)
        return
    await message.answer(feedback.SAVED, reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[kb.back_button(None, plan_card_view(plan_id))]]
    ))


@router.message(ShopPlanFieldStates.value)
async def field_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    if kb.is_cancel_text(message.text) and await try_legacy_cancel(
        message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    ):
        return
    data = await state.get_data()
    code = str(data.get(FIELD_KEY) or "")
    # Scope is checked again at the write: the plan must still belong to this shop.
    plan, profile, refusal = await _shop_plan(
        session, db_user, int(data.get(PLAN_ID_KEY) or 0),
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
    if plan is None or profile is None or code not in BASIC_FIELDS:
        await state.set_state(None)
        await message.answer(refusal or feedback.NOT_FOUND, reply_markup=with_cancel_row(None, CANCEL_CODE))
        return
    try:
        await set_basic_field(session, plan, code, message.text or "", staff=shop_quota_staff(profile))
    except ValueError as exc:
        await message.answer(html.escape(str(exc)), reply_markup=with_cancel_row(None, CANCEL_CODE))
        return
    await session.commit()
    await _show_card(message, state, int(plan.id))
