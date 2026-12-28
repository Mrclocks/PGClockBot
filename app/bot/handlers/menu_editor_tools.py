"""Menu editor tools beside a menu's edit panel: «👁 نمایش و پنهان» and «↺ پیش‌فرض این منو».

Callback data ``edx:<a|r>:<view>:<screen>[:<key>:<0|1>]``: ``v`` lists the main menu's buttons
with a mark for the shown ones, ``s`` shows (``1``) or hides (``0``) one of them, ``z`` asks before
the reset and ``x`` resets the menu. Every step re-checks the editor switch, edit mode and the
actor's audience; the services write only in the actor's own settings.
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.edit_mode import EDIT_CALLBACK_ROOT, MENU_TOOLS_ROOT, audience_code
from app.bot.handlers.screen_editor import (
    TEXT_EDIT_MODE_EXPIRED,
    TEXT_FEATURE_OFF,
    TEXT_SHOP_BOT_ONLY,
    EditorScreen,
    colorable_buttons,
    load_screen,
    panel_for,
    shop_editor_actor,
)
from app.bot.screen_registry import SCREENS
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.main_menu_items import (
    MAIN_MENU_SCREENS,
    TEXT_CHILD_MEANS,
    TEXT_SHOP_HIDDEN_MEANS,
    menu_items,
    set_menu_item_shown,
)
from app.services.menu_reset import MenuLook, reset_menu_look
from app.services.shop_menu_order import CHILD_ITEM
from app.services.screen_editor import EditorActor, can_edit_label, edit_mode_store, is_editor_enabled
from app.services.user_errors import domain_error_text
from app.services.users import on

logger = logging.getLogger(__name__)

owner_router = Router(name="menu_editor_tools_owner")
shop_router = Router(name="menu_editor_tools_shop")

_REQUEST = re.compile(r"^edx:(a|r):(v|z|x):([a-z][a-z0-9._]{0,23})$")
_SHOW = re.compile(r"^edx:(a|r):s:([a-z][a-z0-9._]{0,23}):([a-z_]{1,24}):([01])$")

BTN_RESET_CONFIRM = "✅ بله، برگردان"
BTN_KEEP = "↩️ نه، برگرد"
MARK_SHOWN = "✅"
MARK_HIDDEN = "⬜️"
TEXT_VISIBILITY = (
    "👁 <b>دکمه‌های منوی اصلی</b>\n"
    "روی هر دکمه بزنید تا نمایش داده شود یا پنهان شود.\n"
    f"{TEXT_SHOP_HIDDEN_MEANS}\n"
    "منوی اصلی ادمین و مشتری یکی است."
)
TEXT_LOYALTY_OFF = "باشگاه مشتریان خاموش است؛ دکمه‌اش تا روشن شدن باشگاه دیده نمی‌شود."
TEXT_SHOWN = "✅ دکمه نمایش داده می‌شود."
TEXT_HIDDEN = "دکمه پنهان شد."
TEXT_RESET_ASK = (
    "↺ <b>پیش‌فرض منوی «{title}»</b>\n\n"
    "متن و رنگ دکمه‌ها، تیتر، توضیح و چیدمان ردیف‌های این منو به حالت اولیهٔ ربات برمی‌گردد.\n"
    "رنگ‌هایی که با دکمه‌های منوهای دیگر مشترک است، آن‌جا هم برمی‌گردد.\n"
    "دکمه‌هایی که پنهان یا نمایش داده می‌شوند و ترتیب منوی اصلی عوض نمی‌شوند."
)
TEXT_RESET_DONE = "✅ این منو به حالت پیش‌فرض برگشت."


@dataclass(frozen=True, slots=True)
class ToolRequest:
    audience: str
    view: str
    screen_id: str
    key: str = ""
    shown: bool = False


def parse_request(data: str | None) -> ToolRequest | None:
    show = _SHOW.match(data or "")
    if show is not None:
        audience, screen_id, key, shown = show.groups()
        if screen_id not in MAIN_MENU_SCREENS:
            return None
        return ToolRequest(audience, "s", screen_id, key=key, shown=shown == "1")
    match = _REQUEST.match(data or "")
    if match is None or match.group(3) not in SCREENS:
        return None
    audience, view, screen_id = match.groups()
    if view == "v" and screen_id not in MAIN_MENU_SCREENS:
        return None
    return ToolRequest(audience, view, screen_id)


def _cb(actor: EditorActor, *parts: object) -> str:
    return ":".join([MENU_TOOLS_ROOT, audience_code(actor), *map(str, parts)])


def visibility_view(actor: EditorActor, screen: EditorScreen) -> tuple[str, InlineKeyboardMarkup]:
    ui = screen.ui
    items = menu_items(kb._menu_order(ui), screen.menu_catalog, for_shop=actor.for_reseller)
    rows = [
        [
            InlineKeyboardButton(
                text=f"{MARK_SHOWN if item.shown else MARK_HIDDEN} {item.label}",
                callback_data=_cb(actor, "s", screen.spec.id, item.key, 0 if item.shown else 1),
            )
        ]
        for item in items
    ]
    rows.append([kb.back_button(None, f"{EDIT_CALLBACK_ROOT}:{audience_code(actor)}:o:{screen.spec.id}")])
    text = TEXT_VISIBILITY
    if any(item.key == CHILD_ITEM for item in items):
        text = f"{text}\n\n{TEXT_CHILD_MEANS}"
    if any(item.key == "loyalty" and item.shown for item in items) and not on(ui.get("loyalty_enabled")):
        text = f"{text}\n\n{TEXT_LOYALTY_OFF}"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def reset_ask_view(actor: EditorActor, screen: EditorScreen) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [InlineKeyboardButton(text=BTN_RESET_CONFIRM, callback_data=_cb(actor, "x", screen.spec.id), style="danger")],
        [InlineKeyboardButton(text=BTN_KEEP, callback_data=f"{EDIT_CALLBACK_ROOT}:{audience_code(actor)}:o:{screen.spec.id}")],
    ]
    return TEXT_RESET_ASK.format(title=html.escape(screen.spec.title)), InlineKeyboardMarkup(inline_keyboard=rows)


def menu_look(actor: EditorActor, screen: EditorScreen) -> MenuLook:
    return MenuLook(
        screen_id=screen.spec.id,
        audience=screen.spec.audience.value,
        label_keys=tuple(b.label_key for b in screen.buttons if b.label_key and can_edit_label(actor, b.label_key)),
        style_ids=tuple(button.style_id for _index, button, _color in colorable_buttons(actor, screen)),
        has_rows=screen.body is not None,
    )


async def _check_editing(session: AsyncSession, actor: EditorActor) -> None:
    if not await is_editor_enabled(session):
        raise ValueError(TEXT_FEATURE_OFF)
    if not edit_mode_store.is_active(actor):
        raise ValueError(TEXT_EDIT_MODE_EXPIRED)


async def _step(
    session: AsyncSession, actor: EditorActor, request: ToolRequest
) -> tuple[str | None, tuple[str, InlineKeyboardMarkup]]:
    screen = await load_screen(session, actor, request.screen_id)
    if request.view == "v":
        return None, visibility_view(actor, screen)
    if request.view == "z":
        return None, reset_ask_view(actor, screen)
    if request.view == "s":
        await set_menu_item_shown(
            session,
            actor,
            key=request.key,
            shown=request.shown,
            current_order=kb._menu_order(screen.ui),
            catalog=screen.menu_catalog,
            show_flags=kb.sync_show_flags_for_order,
        )
        edit_mode_store.extend(actor)
        screen = await load_screen(session, actor, request.screen_id)
        return (TEXT_SHOWN if request.shown else TEXT_HIDDEN), visibility_view(actor, screen)
    await reset_menu_look(session, actor, menu_look(actor, screen))
    edit_mode_store.extend(actor)
    return TEXT_RESET_DONE, panel_for(actor, await load_screen(session, actor, request.screen_id))


async def _handle(callback: CallbackQuery, session: AsyncSession, actor: EditorActor, request: ToolRequest) -> None:
    try:
        await _check_editing(session, actor)
        toast, (text, markup) = await _step(session, actor, request)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(toast)
    await safe_edit_text(callback.message, text, reply_markup=markup)


# Literal prefixes (MENU_TOOLS_ROOT) keep the handlers visible to the callback contract check.
@owner_router.callback_query(F.data.startswith("edx:a:"))
async def owner_tools(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    request = parse_request(callback.data)
    if request is None or request.audience != "a":
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await _handle(callback, session, EditorActor(user_id=int(db_user.id), shop_id=None), request)


@shop_router.callback_query(F.data.startswith("edx:r:"))
async def shop_tools(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    request = parse_request(callback.data)
    if request is None or request.audience != "r":
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    actor = await shop_editor_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        text = TEXT_SHOP_BOT_ONLY if not is_reseller_bot else feedback.NO_SHOP_SETTINGS_ACCESS
        await callback.answer(text, show_alert=True)
        return
    await _handle(callback, session, actor, request)
