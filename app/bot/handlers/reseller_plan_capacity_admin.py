"""Owner bot: the volume, user count, period and renewal price of a reseller subscription plan.

The plan card (``admin_plans``) shows one button per number; each asks for the new value, saves it
through ``reseller_plan_capacity`` and reopens the card.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import is_platform_admin, platform_pg_quota_staff, require_bot_owner_handler
from app.bot.nav_input import PROMPT_MSG_ID, ask_text, delete_user_message, try_legacy_cancel, with_cancel_row
from app.bot.screen_replay import replay_screen
from app.bot.tg_utils import parse_bot_int
from app.db.models import BotUser, ResellerPlan
from app.services import bot_feedback_texts as feedback
from app.services.billing import sync_plan_billing_rate
from app.services.reseller_plan_capacity import CAPACITY_FIELDS, has_capacity_fields, set_capacity_field

router = Router(name="reseller_plan_capacity_admin")

CALLBACK_PREFIX = "adm:resplan:cap:"
CANCEL_CODE = "adm_pln"
PLAN_ID_KEY = "resplan_cap_plan_id"
FIELD_KEY = "resplan_cap_field"


class CapacityStates(StatesGroup):
    value = State()


def plan_card_view(plan_id: int) -> str:
    return f"adm:resplan:view:{int(plan_id)}"


def capacity_rows(plan: ResellerPlan) -> list[list[InlineKeyboardButton]]:
    """The plan card's capacity buttons, two per row; none for packs and «ظرفیت فعلی»."""
    if not has_capacity_fields(plan):
        return []
    buttons = [
        InlineKeyboardButton(text=f"✏️ {field.label}", callback_data=f"{CALLBACK_PREFIX}{code}:{int(plan.id)}")
        for code, field in CAPACITY_FIELDS.items()
    ]
    return [buttons[index:index + 2] for index in range(0, len(buttons), 2)]


def _parse_callback(data: str | None) -> tuple[str, int] | None:
    parts = (data or "").removeprefix(CALLBACK_PREFIX).split(":")
    if len(parts) != 2 or parts[0] not in CAPACITY_FIELDS or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1])


@router.callback_query(F.data.startswith(CALLBACK_PREFIX))
@require_bot_owner_handler
async def capacity_ask(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if not is_platform_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    parsed = _parse_callback(callback.data)
    plan = await session.get(ResellerPlan, parsed[1]) if parsed else None
    if parsed is None or plan is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    if not has_capacity_fields(plan):
        await callback.answer("این مقدار فقط برای پلن اشتراک نمایندگی است.", show_alert=True)
        return
    code, plan_id = parsed
    await callback.answer()
    await state.update_data(**{PLAN_ID_KEY: plan_id, FIELD_KEY: code})
    await ask_text(
        callback,
        state,
        prompt=CAPACITY_FIELDS[code].prompt,
        cancel_code=CANCEL_CODE,
        return_to=plan_card_view(plan_id),
        fsm_state=CapacityStates.value,
        edit=True,
    )


async def _show_card(message: Message, state: FSMContext, plan_id: int) -> None:
    """Reopen the plan card in the prompt's place, or as a new message when that is gone."""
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


async def _refuse(message: Message, text: str) -> None:
    """Wrong value: say why, stay on the step, and offer the way back to the card."""
    await message.answer(html.escape(text), reply_markup=with_cancel_row(None, CANCEL_CODE))


@router.message(CapacityStates.value)
@require_bot_owner_handler
async def capacity_save(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if not is_platform_admin(db_user):
        await state.clear()
        return
    if kb.is_cancel_text(message.text) and await try_legacy_cancel(message, state, session, db_user):
        return
    data = await state.get_data()
    code = str(data.get(FIELD_KEY) or "")
    plan = await session.get(ResellerPlan, int(data.get(PLAN_ID_KEY) or 0))
    if plan is None or code not in CAPACITY_FIELDS:
        await state.set_state(None)
        await message.answer(feedback.NOT_FOUND, reply_markup=with_cancel_row(None, CANCEL_CODE))
        return
    try:
        value = parse_bot_int(message.text)
    except ValueError:
        await _refuse(message, feedback.ENTER_VALID_NUMBER)
        return
    try:
        staff = await platform_pg_quota_staff() if CAPACITY_FIELDS[code].owner_capped else None
        await set_capacity_field(session, plan, code, value, staff=staff)
    except ValueError as exc:
        await _refuse(message, str(exc))
        return
    await sync_plan_billing_rate(session, plan)
    await session.commit()
    await _show_card(message, state, int(plan.id))
