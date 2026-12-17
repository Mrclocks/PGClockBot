"""Handler for the «🏠 منوی اصلی» inline button attached to messages without a back button.

For customers this restarts the bot's main menu (fresh welcome + reply keyboard, like ``/start``).
For platform admins on the main bot it opens the admin panel; for shop staff on a shop bot it
opens the shop's management panel. The message the button was tapped on is removed once the menu
is up; the button under a record (``MAIN_MENU_KEEP_CALLBACK``) leaves the record in place.
"""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.reply_nav import open_admin_home, open_reseller_home
from app.bot.handlers.start import render_home
from app.bot.tapped_exit import dismiss_tapped_message, step_prompt_id
from app.db.models import BotUser
from app.services.main_menu_button import MAIN_MENU_CALLBACK, MAIN_MENU_CALLBACKS
from app.services.reseller_access import effective_menu_role

router = Router(name="main_menu")


@router.callback_query(F.data.in_(MAIN_MENU_CALLBACKS))
async def cb_main_menu(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    bot: Bot | None = None,
) -> None:
    await callback.answer()
    message = callback.message
    prompt_id = await step_prompt_id(state, int(message.chat.id)) if isinstance(message, Message) else None
    await state.clear()
    if message is None:
        return
    await _open_menu(
        message, session, db_user, state, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if bot is not None and callback.data == MAIN_MENU_CALLBACK and isinstance(message, Message):
        await dismiss_tapped_message(bot, message, prompt_id=prompt_id)


async def _open_menu(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    role = await effective_menu_role(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if role == "admin" and not is_reseller_bot:
        await open_admin_home(
            message,
            session,
            db_user,
            state,
            push=False,
            is_reseller_bot=False,
            prefer_edit=False,
        )
        return
    if role == "reseller" and is_reseller_bot:
        await open_reseller_home(
            message,
            session,
            db_user,
            state,
            is_reseller_bot=True,
            reseller_owner_id=reseller_owner_id,
            push=False,
            prefer_edit=False,
        )
        return
    await render_home(
        message,
        session,
        db_user,
        seed_reply_kb=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
