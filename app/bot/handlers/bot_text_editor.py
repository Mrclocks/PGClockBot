"""In-menu editor for the fixed texts of a message (``bot_texts``), with premium emoji.

While edit mode is on, a message built from one group of texts carries «✏️ ویرایش متن‌های این
پیام», and the panels of the wallet and service-card menus link to their group. Callback data
``edt:<a|r>:<view>:<group>[:<index>]:<mode>``: ``g`` opens the list as a new message (from the
message itself), ``p`` in place of a menu panel, ``l`` the list again, ``t`` asks for a text,
``r`` restores its default, ``x`` closes the list. ``mode`` is ``m`` (opened from a message) or ``p`` (from a panel),
so «بازگشت» leads where the person came from. Every step re-checks the editor switch and edit
mode, and the service writes only in the actor's own settings.
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.edit_mode import EDIT_CALLBACK_ROOT, TEXT_EDIT_ROOT
from app.bot.handlers.screen_editor import TEXT_EDIT_MODE_EXPIRED, TEXT_FEATURE_OFF, shop_editor_actor
from app.bot.reply_keyboard_state import is_menu_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.bot_text_edits import group_text, reset_bot_text, save_bot_text
from app.services.bot_text_render import text_html, text_plain
from app.services.bot_texts import BUTTON, GROUPS_BY_ID, SCREEN_TEXT_GROUPS, BotText, BotTextGroup
from app.services.screen_editor import EditorActor, edit_mode_store, is_editor_enabled
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

owner_router = Router(name="bot_text_editor_owner")
shop_router = Router(name="bot_text_editor_shop")

_REQUEST = re.compile(r"^edt:(a|r):(g|p|l|t|r|x):([a-z]{2,8})(?::(\d{1,2}))?(?::([mp]))?$")
_NEEDS_INDEX = frozenset({"t", "r"})
_GROUP_SCREENS = {group_id: screen_id for screen_id, group_id in SCREEN_TEXT_GROUPS.items()}
PREVIEW_LENGTH = 24

BTN_RESET = "↺ متن پیش‌فرض"
BTN_BACK = "⬅️ بازگشت"
BTN_DONE = "✅ پایان"
TEXT_SAVED = "✅ متن ذخیره شد."
TEXT_RESET = "✅ متن پیش‌فرض برگشت."
TEXT_LIST_HINT = "روی یک متن بزنید تا آن را عوض کنید؛ ایموجی پریمیوم هم می‌شود. تغییر از پیام بعدی دیده می‌شود."


class BotTextStates(StatesGroup):
    owner_text = State()
    shop_text = State()


_PROMPT_STATES = frozenset({BotTextStates.owner_text.state, BotTextStates.shop_text.state})


@dataclass(frozen=True, slots=True)
class TextRequest:
    audience: str
    view: str
    group_id: str
    index: int = -1
    mode: str = "m"


def parse_request(data: str | None) -> TextRequest | None:
    match = _REQUEST.match(data or "")
    if match is None:
        return None
    audience, view, group_id, index, mode = match.groups()
    if group_id not in GROUPS_BY_ID or (view in _NEEDS_INDEX) != (index is not None):
        return None
    if view in {"g", "p"}:
        mode = "m" if view == "g" else "p"
    if mode is None:
        return None
    return TextRequest(audience, view, group_id, int(index) if index is not None else -1, mode)


def _cb(request: TextRequest, view: str, index: int | None = None) -> str:
    parts = [TEXT_EDIT_ROOT, request.audience, view, request.group_id]
    if index is not None:
        parts.append(str(index))
    return ":".join([*parts, request.mode])


def _preview(ui: dict[str, str], text: BotText) -> str:
    shown = " ".join(text_plain(ui, text.key).split())
    return shown if len(shown) <= PREVIEW_LENGTH else shown[: PREVIEW_LENGTH - 1] + "…"


def list_view(request: TextRequest, group: BotTextGroup, ui: dict[str, str]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [InlineKeyboardButton(text=f"✏️ {text.label}: {_preview(ui, text)}", callback_data=_cb(request, "t", index))]
        for index, text in enumerate(group.texts)
    ]
    screen_id = _GROUP_SCREENS.get(group.id)
    if request.mode == "p" and screen_id:
        back = f"{EDIT_CALLBACK_ROOT}:{request.audience}:o:{screen_id}"
        rows.append([InlineKeyboardButton(text=BTN_BACK, callback_data=back)])
    else:
        rows.append([InlineKeyboardButton(text=BTN_DONE, callback_data=_cb(request, "x"))])
    text = f"✏️ <b>متن‌های {html.escape(group.title)}</b>\n{TEXT_LIST_HINT}"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def prompt_view(request: TextRequest, text: BotText, ui: dict[str, str]) -> tuple[str, InlineKeyboardMarkup]:
    lines = [
        f"✏️ <b>{html.escape(text.label)}</b>",
        f"فعلی: {text_html(ui, text.key)}",
        f"پیش‌فرض: {html.escape(text.default)}",
        "",
        "متن تازه را بفرستید." if text.kind != BUTTON else "متن تازهٔ دکمه را بفرستید؛ ایموجی پریمیوم آیکن دکمه می‌شود.",
        f"حداکثر {text.max_length} کاراکتر{'، یک خط' if text.kind == BUTTON else ''}.",
    ]
    if text.placeholders:
        names = " ".join(f"<code>{{{name}}}</code>" for name in text.placeholders)
        lines.append(f"متغیرها: {names}")
    lines.append("برای انصراف: انصراف")
    rows = [
        [InlineKeyboardButton(text=BTN_RESET, callback_data=_cb(request, "r", request.index))],
        [InlineKeyboardButton(text=BTN_BACK, callback_data=_cb(request, "l"))],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _require_edit_mode(session: AsyncSession, actor: EditorActor) -> None:
    if not await is_editor_enabled(session):
        raise ValueError(TEXT_FEATURE_OFF)
    if not edit_mode_store.is_active(actor):
        raise ValueError(TEXT_EDIT_MODE_EXPIRED)


async def _handle(
    callback: CallbackQuery, session: AsyncSession, actor: EditorActor, request: TextRequest, state: FSMContext
) -> None:
    if request.view == "x":
        await _close(callback, state)
        return
    try:
        await _require_edit_mode(session, actor)
        group = GROUPS_BY_ID[request.group_id]
        if request.view != "t" and await state.get_state() in _PROMPT_STATES:
            # Leaving a prompt: a later message must not be saved as its answer.
            await state.set_state(None)
        toast = None
        if request.view == "r":
            _group, text = group_text(request.group_id, request.index)
            await reset_bot_text(session, actor, text)
            edit_mode_store.extend(actor)
            toast = TEXT_RESET
        ui = await get_all_settings(session, reseller_id=actor.settings_scope)
        if request.view == "t":
            _group, text = group_text(request.group_id, request.index)
            await state.set_state(BotTextStates.shop_text if actor.for_reseller else BotTextStates.owner_text)
            await state.update_data(edt_group=group.id, edt_index=request.index, edt_key=text.key, edt_mode=request.mode)
            view = prompt_view(request, text, ui)
        else:
            view = list_view(request, group, ui)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(toast)
    if callback.message is None:
        return
    text, markup = view
    if request.view == "g":
        # Opened under a customer message: keep that message and open the list below it.
        await callback.message.answer(text, reply_markup=markup)
    else:
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def _close(callback: CallbackQuery, state: FSMContext) -> None:
    """«✅ پایان»: drop a pending prompt and remove the editor message."""
    if await state.get_state() in _PROMPT_STATES:
        await state.set_state(None)
    await callback.answer()
    if callback.message is None:
        return
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        # Too old to delete: leave it; the next edit mode opens a fresh list anyway.
        logger.debug("bot text editor list not deleted", exc_info=True)


async def _save_text(message: Message, state: FSMContext, session: AsyncSession, actor: EditorActor) -> None:
    data = await state.get_data()
    ui = await get_all_settings(session, reseller_id=actor.settings_scope)
    if is_menu_tap(message, ui):
        # The person left the editor by tapping a menu button: stop waiting and let navigation run.
        await state.set_state(None)
        raise SkipHandler()
    request = TextRequest(
        "r" if actor.for_reseller else "a", "l", str(data.get("edt_group") or ""), mode=str(data.get("edt_mode") or "m")
    )
    cancelled = kb.is_cancel_text((message.text or "").strip())
    try:
        group, text = group_text(request.group_id, int(data.get("edt_index") if data.get("edt_index") is not None else -1))
        if text.key != data.get("edt_key"):
            raise ValueError(feedback.INVALID)
        await _require_edit_mode(session, actor)
        if not cancelled:
            await save_bot_text(session, actor, text, raw=message.text, entities=message.entities)
            edit_mode_store.extend(actor)
            ui = await get_all_settings(session, reseller_id=actor.settings_scope)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    await state.set_state(None)
    body, markup = list_view(request, group, ui)
    await message.answer(f"{feedback.CANCELLED if cancelled else TEXT_SAVED}\n\n{body}", reply_markup=markup)


# ── Routers ──────────────────────────────────────────────────────────────────


@owner_router.callback_query(F.data.startswith(f"{TEXT_EDIT_ROOT}:a:"))
async def owner_texts(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    request = parse_request(callback.data)
    if request is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    # The owner-principal middleware on this router already admitted the actor.
    await _handle(callback, session, EditorActor(user_id=int(db_user.id), shop_id=None), request, state)


@owner_router.message(BotTextStates.owner_text)
async def owner_text_answer(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    await _save_text(message, state, session, EditorActor(user_id=int(db_user.id), shop_id=None))


@shop_router.callback_query(F.data.startswith(f"{TEXT_EDIT_ROOT}:r:"))
async def shop_texts(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    request = parse_request(callback.data)
    actor = await shop_editor_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if request is None or actor is None:
        await callback.answer(feedback.INVALID if request is None else feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)
        return
    await _handle(callback, session, actor, request, state)


@shop_router.message(BotTextStates.shop_text)
async def shop_text_answer(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await shop_editor_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await state.set_state(None)
        await message.answer(feedback.NO_SHOP_SETTINGS_ACCESS)
        return
    await _save_text(message, state, session, actor)
