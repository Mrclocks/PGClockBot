"""Screens of the owner's admin panel added with the eight-door home.

«📊 گزارش‌ها» and «🎧 پشتیبانی» under the home, the audience step of «✍️ پیام جدید», «🎨 ظاهر و دکمه‌ها» about how
the bot looks, and the group screens of the settings menu. They only list buttons whose own handlers keep their
guards; nothing here changes a setting.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import menu_nav as nav
from app.bot.admin_menu import (
    admin_appearance_keyboard,
    admin_reports_hub_keyboard,
    admin_support_hub_keyboard,
)
from app.bot.admin_menu_entries import (
    APPEARANCE_CALLBACK,
    NEW_BROADCAST_CALLBACK,
    REPORTS_HUB_CALLBACK,
    SUPPORT_HUB_CALLBACK,
    SupportExtras,
)
from app.bot.outage_board_entries import OPEN_OUTAGES_LINE, platform_open_outages
from app.bot.settings_groups import GROUPS, SettingsGroup
from app.db.models import BotUser
from app.services.admin_home_summary import payments_blocked
from app.services.admin_counters import platform_pending_counts
from app.services.numbers import to_fa_digits
from app.services.outage_settings import outage_policy
from app.services.menu_appearance import customized_appearance_count, customized_appearance_line
from app.services.screen_titles import screen_caption, screen_heading, with_caption
from app.services.users import DEFAULT_SETTINGS, get_all_settings

router = Router(name="admin_menu_nav")

def _group_keyboard(group: SettingsGroup, ui: dict) -> InlineKeyboardMarkup:
    # Local import: nav_inline imports this package's helpers.
    from app.bot.nav_inline import admin_settings_group_keyboard

    return admin_settings_group_keyboard(group, ui, payment_warning=payments_blocked(ui))


# Settings screen → its keyboard; each callback opens the screen of the same id.
SETTINGS_GROUPS: dict[str, tuple[str, Callable[[dict], InlineKeyboardMarkup]]] = {
    APPEARANCE_CALLBACK: ("a.look", admin_appearance_keyboard),
    **{group.callback: (group.screen_id, partial(_group_keyboard, group)) for group in GROUPS},
}


async def _is_owner(message: Message, session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool) -> bool:
    # Local import: reply_nav imports this module's openers, so a module-level import would be circular.
    from app.bot.handlers.reply_nav import _deny_unless_owner

    return await _deny_unless_owner(message, session, db_user, is_reseller_bot=is_reseller_bot)


async def open_admin_reports_hub(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    push: bool = True,
    is_reseller_bot: bool = False,
) -> None:
    from app.bot.nav_inline import present_nav_panel

    if not await _is_owner(message, session, db_user, is_reseller_bot=is_reseller_bot):
        return
    ui = await get_all_settings(session)
    if state is not None:
        await nav.set_nav_level(state, nav.NAV_ADMIN_REPORTS, push=push)
    await present_nav_panel(
        message,
        text=with_caption(screen_heading(ui, "a.reports"), screen_caption(ui, "a.reports")),
        inline=admin_reports_hub_keyboard(ui),
        state=state,
    )


async def open_admin_support_hub(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
) -> None:
    """Customer tickets and, while customers may report outages or one is open, the outage board."""
    from app.bot.nav_inline import present_nav_panel

    if not await _is_owner(message, session, db_user, is_reseller_bot=is_reseller_bot):
        return
    ui = await get_all_settings(session)
    queue = await platform_pending_counts(session)
    open_outages = await platform_open_outages(session)
    text = with_caption(screen_heading(ui, "a.support"), screen_caption(ui, "a.support"))
    if open_outages:
        text = f"{text}\n\n{OPEN_OUTAGES_LINE.format(count=to_fa_digits(open_outages))}"
    extras = SupportExtras(show_outages=outage_policy(ui).enabled, open_outages=open_outages)
    if state is not None:
        # Its «بازگشت» and the reply keyboard both lead back to the admin home.
        await nav.set_nav_level(state, nav.NAV_ADMIN, push=False)
    await present_nav_panel(
        message,
        text=text,
        inline=admin_support_hub_keyboard(ui, pending_tickets=queue.tickets, extras=extras),
        state=state,
    )


async def open_new_broadcast(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
) -> None:
    """The audience of a new group message; each choice starts the existing compose flow."""
    # Local import: nav_inline imports the handler package through its screens.
    from app.bot.nav_inline import admin_broadcast_audience_keyboard, present_nav_panel

    if not await _is_owner(message, session, db_user, is_reseller_bot=is_reseller_bot):
        return
    ui = await get_all_settings(session)
    if state is not None:
        await nav.set_nav_level(state, nav.NAV_ADMIN_BROADCAST, push=False)
    await present_nav_panel(
        message,
        text=with_caption(screen_heading(ui, "a.broadcast.new"), screen_caption(ui, "a.broadcast.new")),
        inline=admin_broadcast_audience_keyboard(ui),
        state=state,
    )


def settings_group_text(ui: dict[str, str], screen_id: str) -> str:
    """Heading and caption; the appearance screen also says how much was changed before."""
    text = with_caption(screen_heading(ui, screen_id), screen_caption(ui, screen_id))
    if screen_id != "a.look":
        return text
    note = customized_appearance_line(customized_appearance_count(ui, DEFAULT_SETTINGS))
    return f"{text}\n\n{note}" if note else text


async def open_settings_group(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    callback_data: str,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
) -> None:
    from app.bot.nav_inline import present_nav_panel

    if not await _is_owner(message, session, db_user, is_reseller_bot=is_reseller_bot):
        return
    screen_id, build = SETTINGS_GROUPS[callback_data]
    ui = await get_all_settings(session)
    if state is not None:
        await nav.set_nav_level(state, nav.NAV_ADMIN_SETTINGS, push=False)
    await present_nav_panel(message, text=settings_group_text(ui, screen_id), inline=build(ui), state=state)


@router.callback_query(F.data == REPORTS_HUB_CALLBACK)
async def nv_adm_reports(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
) -> None:
    await callback.answer()
    if not callback.message:
        return
    await open_admin_reports_hub(
        callback.message, session, db_user, state, push=False, is_reseller_bot=is_reseller_bot
    )


@router.callback_query(F.data == SUPPORT_HUB_CALLBACK)
async def nv_adm_support(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
) -> None:
    await callback.answer()
    if not callback.message:
        return
    await open_admin_support_hub(callback.message, session, db_user, state, is_reseller_bot=is_reseller_bot)


@router.callback_query(F.data == NEW_BROADCAST_CALLBACK)
async def nv_adm_new_broadcast(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
) -> None:
    await callback.answer()
    if not callback.message:
        return
    await open_new_broadcast(callback.message, session, db_user, state, is_reseller_bot=is_reseller_bot)


@router.callback_query(F.data.in_(SETTINGS_GROUPS.keys()))
async def adm_settings_group(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
) -> None:
    await callback.answer()
    if not callback.message:
        return
    await open_settings_group(
        callback.message, session, db_user, callback.data, state, is_reseller_bot=is_reseller_bot
    )
