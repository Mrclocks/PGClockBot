"""«✏️ نام‌گذاری سرویس» on a service's «⚙️ بیشتر»: the customer gives the service their own name.

The name is the same one the Mini App sets (``service_preferences.set_display_name``); the services
list and the card show it in place of the panel username. Empty or «🗑 حذف نام» clears it.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.nav_inline import SERVICE_NAME_PREFIX, SERVICES_LIST_CALLBACK
from app.bot.nav_input import (
    CANCEL_CODE_KEY,
    PROMPT_CHAT_ID,
    PROMPT_MSG_ID,
    RETURN_TO_KEY,
    CancelEntry,
    ask_text,
    finish_text_step,
    register_cancel_code,
    try_legacy_cancel,
)
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, UserService
from app.services import bot_feedback_texts as feedback
from app.services.service_preferences import DISPLAY_NAME_MAX, set_display_name
from app.services.service_scope import customer_may_use_service
from app.services.users import current_shop_reseller_id, get_all_settings

router = Router(name="service_naming")

CANCEL_CODE = "svc_name"
CLEAR_PREFIX = "svc:nmx:"
SERVICE_KEY = "naming_service_id"
PROMPT = (
    "✏️ <b>نام‌گذاری سرویس</b> <code>{username}</code>\n\n"
    "یک نام دلخواه بفرستید تا این سرویس را راحت پیدا کنید (حداکثر {limit} نویسه)، "
    "مثلاً «گوشی مامان» یا «لپ‌تاپ کار».\n"
    "نام شما فقط در ربات نمایش داده می‌شود و نام اصلی سرویس تغییر نمی‌کند."
)
CURRENT = "\n\nنام فعلی: <b>{name}</b>"
SAVED = "✅ نام سرویس ذخیره شد: <b>{name}</b>"
CLEARED = "✅ نام سرویس برداشته شد."
CLEAR_TEXT = "🗑 حذف نام"
BACK_TO_SERVICE = "⬅️ بازگشت به سرویس"
TEXT_ONLY = "لطفاً نام را به‌صورت متن بفرستید."


class ServiceNamingStates(StatesGroup):
    name = State()


def _service_id(data: str | None, prefix: str) -> int | None:
    raw = (data or "").removeprefix(prefix)
    return int(raw) if raw.isdigit() and 0 < int(raw) < 2**31 else None


async def _own_service(session: AsyncSession, db_user: BotUser, service_id: int | None) -> UserService | None:
    """The service when it belongs to the customer and was sold by this bot's shop."""
    service = await session.get(UserService, service_id) if service_id else None
    if not await customer_may_use_service(session, service, db_user.id, current_shop_reseller_id()):
        return None
    return service


def _done_markup(ui: dict, service_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=BACK_TO_SERVICE, callback_data=f"svc:view:{service_id}")],
            [kb.back_button(ui, SERVICES_LIST_CALLBACK)],
        ]
    )


@router.callback_query(F.data.startswith(SERVICE_NAME_PREFIX))
async def ask_service_name(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    service = await _own_service(session, db_user, _service_id(callback.data, SERVICE_NAME_PREFIX))
    if service is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    prompt = PROMPT.format(username=html.escape(service.pg_username or ""), limit=DISPLAY_NAME_MAX)
    clear = None
    if service.display_name:
        prompt += CURRENT.format(name=html.escape(service.display_name))
        clear = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=CLEAR_TEXT, callback_data=f"{CLEAR_PREFIX}{service.id}")]]
        )
    await state.update_data(**{SERVICE_KEY: int(service.id)})
    await ask_text(
        callback,
        state,
        prompt=prompt,
        cancel_code=CANCEL_CODE,
        return_to=f"svc:view:{service.id}",
        fsm_state=ServiceNamingStates.name,
        extra_inline=clear,
        edit=True,
    )


@router.message(ServiceNamingStates.name)
async def save_service_name(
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
    if message.text is None:
        # A photo or sticker is not an empty name: clearing is only done on purpose, with «🗑 حذف نام».
        await message.answer(TEXT_ONLY)
        return
    service = await _own_service(session, db_user, (await state.get_data()).get(SERVICE_KEY))
    if service is None:
        await state.set_state(None)
        await message.answer(feedback.NOT_FOUND)
        return
    try:
        name = await set_display_name(session, user_id=int(db_user.id), service_id=int(service.id), raw=message.text)
    except ValueError as exc:
        # Stay on the prompt so the customer can send a shorter name.
        await message.answer(html.escape(str(exc)))
        return
    except LookupError:
        await state.set_state(None)
        await message.answer(feedback.NOT_FOUND)
        return
    await state.set_state(None)
    await finish_text_step(
        message,
        state,
        text=SAVED.format(name=html.escape(name)) if name else CLEARED,
        inline=_done_markup(await get_all_settings(session), int(service.id)),
    )


@router.callback_query(F.data.startswith(CLEAR_PREFIX))
async def clear_service_name(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    service = await _own_service(session, db_user, _service_id(callback.data, CLEAR_PREFIX))
    if service is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    try:
        await set_display_name(session, user_id=int(db_user.id), service_id=int(service.id), raw=None)
    except LookupError:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    if await state.get_state() == ServiceNamingStates.name.state:
        # The prompt this button sat on is answered: no typed text or cancel should act on it any more.
        await state.set_state(None)
        await state.update_data(**{PROMPT_MSG_ID: None, PROMPT_CHAT_ID: None, CANCEL_CODE_KEY: None, RETURN_TO_KEY: None})
    if callback.message:
        await safe_edit_text(callback.message, CLEARED, reply_markup=_done_markup(await get_all_settings(session), int(service.id)))


async def _reopen_services(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw) -> None:
    # reply_nav imports the handler modules; importing it here at load time would be circular.
    from app.bot.handlers.reply_nav import open_services_list

    await open_services_list(
        message,
        session,
        db_user,
        state,
        push=False,
        is_reseller_bot=kw.get("is_reseller_bot", False),
        reseller_owner_id=kw.get("reseller_owner_id"),
    )


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen_services))
