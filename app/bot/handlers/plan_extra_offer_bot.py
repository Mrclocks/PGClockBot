"""Bot: a customer plan's «خرید حجم/زمان اضافه» screen, for the owner's plans and a shop's own.

Opened from the plan card. It turns the offer on or off and sets the price of one GB and one
month and the pack sizes buyers see; every change is saved through ``plan_extra_offer``.
"""

from __future__ import annotations

import html
from dataclasses import replace

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import is_platform_admin, resolve_bot_principal_bridge
from app.bot.nav_input import (
    PROMPT_MSG_ID,
    QuickAnswer,
    ask_text,
    delete_user_message,
    try_legacy_cancel,
    with_cancel_row,
)
from app.bot.screen_replay import replay_screen
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Plan
from app.services import bot_feedback_texts as feedback
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm
from app.services.shop_scope import is_platform_admin as staff_is_platform_admin
from app.services.plan_extra_offer import (
    ExtraOffer,
    load_extra_offer,
    offer_lines,
    plan_owner_matches,
    save_extra_offer,
    with_change,
)

router = Router(name="plan_extra_offer_bot")

PREFIX = "pxo:"
VIEW = f"{PREFIX}v:"
TOGGLE = f"{PREFIX}t:"
EDIT = f"{PREFIX}e:"
PLAN_ID_KEY = "pxo_plan_id"
FIELD_KEY = "pxo_field"
OPEN_LABEL = "🛒 خرید حجم/زمان اضافه"
PROMPTS: dict[str, tuple[str, str]] = {
    "gbp": ("💰 قیمت هر گیگ", "قیمت هر گیگ حجم اضافه را به تومان بفرستید:"),
    "mop": ("💰 قیمت هر ماه", "قیمت هر ماه زمان اضافه را به تومان بفرستید:"),
    "vol": ("📦 بسته‌های حجم", "حجم بسته‌ها را به گیگ و جدا با ویرگول بفرستید؛ مثلاً <code>10، 20، 50</code>.\nبرای حذف همه، «🗑 حذف همه» را بزنید:"),
    "dur": ("⏳ بسته‌های زمان", "تعداد ماه بسته‌ها را جدا با ویرگول بفرستید؛ مثلاً <code>1، 3</code>.\nبرای حذف همه، «🗑 حذف همه» را بزنید:"),
}
# «0» is what the pack parser reads as «no packs».
REMOVE_ALL = QuickAnswer("🗑 حذف همه", "0")
QUICK: dict[str, tuple[QuickAnswer, ...]] = {"vol": (REMOVE_ALL,), "dur": (REMOVE_ALL,)}


class ExtraOfferStates(StatesGroup):
    value = State()


def open_offer_row(plan: Plan) -> list[InlineKeyboardButton]:
    """The plan card's button to this screen."""
    return [InlineKeyboardButton(text=OPEN_LABEL, callback_data=f"{VIEW}{int(plan.id)}")]


def _card(plan: Plan) -> str:
    return f"res:plan:view:{int(plan.id)}" if plan.owner_reseller_id else f"adm:plan:view:{int(plan.id)}"


def _cancel_code(plan: Plan) -> str:
    return "rs_pln" if plan.owner_reseller_id else "adm_pln"


def _plan_id(data: str | None, prefix: str) -> int | None:
    raw = (data or "").removeprefix(prefix)
    return int(raw) if raw.isdigit() else None


async def _catalog_staff(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> dict | None:
    """Who edits which catalog: the platform owner on the platform bot, else the shop the person manages plans of."""
    if not is_reseller_bot and is_platform_admin(db_user):
        bridge = await resolve_bot_principal_bridge(session, db_user, is_reseller_bot=False)
        return bridge.staff if bridge is not None and staff_is_platform_admin(bridge.staff) else None
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or profile is None or not has_bot_perm(profile, "plans"):
        return None
    return {"role": "reseller", "bot_user_id": int(owner_id)}


async def _editable_plan(
    session: AsyncSession, db_user: BotUser, plan_id: int | None, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> tuple[Plan | None, dict | None]:
    """(plan, staff) when the person may edit plans of the catalog ``plan`` is in; else (None, None)."""
    staff = await _catalog_staff(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if staff is None or not plan_id:
        return None, None
    plan = await session.get(Plan, int(plan_id))
    if plan is None or not plan_owner_matches(plan, staff):
        return None, None
    return plan, staff


def _screen(plan: Plan, offer: ExtraOffer) -> tuple[str, InlineKeyboardMarkup]:
    pid = int(plan.id)
    rows = [[InlineKeyboardButton(
        text=("✅ " if offer.allow else "⬜️ ") + "خریداران بتوانند حجم/زمان اضافه بخرند",
        callback_data=f"{TOGGLE}{pid}",
    )]]
    if offer.allow:
        buttons = [InlineKeyboardButton(text=label, callback_data=f"{EDIT}{code}:{pid}") for code, (label, _) in PROMPTS.items()]
        rows.extend(buttons[index:index + 2] for index in range(0, len(buttons), 2))
    rows.append([kb.back_button(None, _card(plan))])
    text = "\n".join([f"🛒 <b>{html.escape(plan.name or '')}</b>", "", *offer_lines(offer)])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(callback: CallbackQuery, session: AsyncSession, plan: Plan) -> None:
    if callback.message:
        text, markup = _screen(plan, await load_extra_offer(session, plan))
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.startswith(VIEW))
async def offer_view(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    plan, _staff = await _editable_plan(
        session, db_user, _plan_id(callback.data, VIEW), is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if plan is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await _show(callback, session, plan)


@router.callback_query(F.data.startswith(TOGGLE))
async def offer_toggle(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    plan, staff = await _editable_plan(
        session, db_user, _plan_id(callback.data, TOGGLE), is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if plan is None or staff is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    offer = await load_extra_offer(session, plan)
    try:
        await save_extra_offer(session, staff, plan, replace(offer, allow=not offer.allow))
    except ValueError as exc:
        await session.rollback()
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await session.commit()
    await callback.answer(feedback.SAVED)
    await _show(callback, session, plan)


@router.callback_query(F.data.startswith(EDIT))
async def offer_ask(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    code, _, raw_id = (callback.data or "").removeprefix(EDIT).partition(":")
    plan, _staff = await _editable_plan(
        session, db_user, int(raw_id) if raw_id.isdigit() else None,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
    if plan is None or code not in PROMPTS:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await state.update_data(**{PLAN_ID_KEY: int(plan.id), FIELD_KEY: code})
    await ask_text(
        callback,
        state,
        prompt=PROMPTS[code][1],
        cancel_code=_cancel_code(plan),
        return_to=f"{VIEW}{int(plan.id)}",
        fsm_state=ExtraOfferStates.value,
        edit=True,
        quick=QUICK.get(code, ()),
    )


async def _reopen(message: Message, state: FSMContext, plan: Plan) -> None:
    prompt_id = (await state.get_data()).get(PROMPT_MSG_ID)
    await state.set_state(None)
    await state.update_data(**{PLAN_ID_KEY: None, FIELD_KEY: None, PROMPT_MSG_ID: None})
    if message.from_user is not None and await replay_screen(
        message.bot, user=message.from_user, chat_id=int(message.chat.id),
        data=f"{VIEW}{int(plan.id)}", message_id=int(prompt_id) if prompt_id else None,
    ):
        await delete_user_message(message)
        return
    await message.answer(feedback.SAVED, reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[kb.back_button(None, f"{VIEW}{int(plan.id)}")]]
    ))


@router.message(ExtraOfferStates.value)
async def offer_save(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    if kb.is_cancel_text(message.text) and await try_legacy_cancel(
        message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    ):
        return
    data = await state.get_data()
    code = str(data.get(FIELD_KEY) or "")
    # Scope and permission are checked again at the write.
    plan, staff = await _editable_plan(
        session, db_user, int(data.get(PLAN_ID_KEY) or 0),
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
    if plan is None or staff is None or code not in PROMPTS:
        await state.set_state(None)
        await message.answer(feedback.NOT_FOUND, reply_markup=with_cancel_row(None, "adm_pln"))
        return
    cancel_code = _cancel_code(plan)
    try:
        offer = with_change(await load_extra_offer(session, plan), code, message.text)
        await save_extra_offer(session, staff, plan, offer)
    except ValueError as exc:
        await session.rollback()
        await message.answer(html.escape(str(exc)), reply_markup=with_cancel_row(None, cancel_code))
        return
    await session.commit()
    await _reopen(message, state, plan)
