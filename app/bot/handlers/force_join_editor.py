"""Bot editor of the force-join channel list (owner and shop settings).

«📢 کانال‌ها» in the force-join settings opens the list. «➕ افزودن کانال» asks for the
channel's @username, id or t.me link; tapping a channel edits its button title and invite link,
switches it between required and optional, moves or deletes it, as the web form does.

``owner_router`` serves the platform owner on the main bot, behind the owner-principal
middleware; ``shop_router`` serves a shop owner for their own shop only. The rules live in
``app.services.force_join_edits``; these handlers parse, check the actor, call it and render.
Callback data: ``fje:<a|r>:<view>[:<channel key>[:<arg>]]``.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.button_colors import shop_settings_shop_id
from app.bot.nav_input import CLEAR_ANSWER, QuickAnswer, ask_text, delete_user_message, finish_text_step
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import force_join_edits as edits
from app.services.user_errors import domain_error_text

owner_router = Router(name="force_join_owner")
shop_router = Router(name="force_join_shop")

ROOT = "fje"
SETTINGS_SECTION = "limits"
SETTINGS_SUB = "force"
_PREFIX = {"a": "adm", "r": "res"}
_CANCEL_CODES = {"a": "adm_set", "r": "rs_set"}
_STATE_KEY = "fje_pending"
# l list, n add, i channel, e required, t edit title/link, o order, x/X delete.
VIEWS = frozenset({"l", "n", "i", "e", "t", "o", "x", "X"})
TITLE = "📢 <b>کانال‌های عضویت اجباری</b>"
LIST_HINT = "روی هر کانال بزنید تا ویرایش شود. ربات باید ادمین هر کانال باشد."
EMPTY_LIST = "هنوز کانالی ندارید؛ با «➕ افزودن کانال» اولی را اضافه کنید."
ADD_PROMPT = (
    "شناسهٔ کانال را بفرستید: @username، -100… یا لینک t.me\n"
    "برای کانال خصوصی لینک دعوت (t.me/+…) را بفرستید."
)
ADDED = "✅ کانال اضافه شد. ربات را ادمین کانال کنید تا عضویت بررسی شود."
DELETE_CONFIRM = "⚠️ «{label}» از کانال‌های اجباری حذف شود؟"
# Field code in callback data -> (label, prompt).
FIELDS = {
    "n": ("عنوان دکمه", "عنوانی که روی دکمهٔ این کانال می‌آید را بفرستید، یا «↩️ عنوان پیش‌فرض» را بزنید."),
    "k": ("لینک دعوت", "لینک عضویت (https://t.me/…) را بفرستید، یا «🗑 پاک کردن» را بزنید."),
}
# «-» is what the service reads as «clear»; one tap instead of typing it.
FIELD_QUICK = {"n": (QuickAnswer("↩️ عنوان پیش‌فرض", edits.CLEAR_VALUE),), "k": (CLEAR_ANSWER,)}


class OwnerForceJoinInput(StatesGroup):
    value = State()


class ShopForceJoinInput(StatesGroup):
    value = State()


@dataclass(frozen=True, slots=True)
class Actor:
    """Who edits: the platform (``shop_id`` None) or one shop."""

    audience: str
    shop_id: int | None

    def data(self, view: str, *args: object) -> str:
        return ":".join([ROOT, self.audience, view, *(str(a) for a in args)])

    @property
    def settings_back(self) -> str:
        return f"{_PREFIX[self.audience]}:st:sub:{SETTINGS_SECTION}:{SETTINGS_SUB}"

    @property
    def input_state(self) -> State:
        return ShopForceJoinInput.value if self.audience == "r" else OwnerForceJoinInput.value


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def channel_list_rows(sec_id: str, sub_id: str, *, for_reseller: bool) -> list[list[InlineKeyboardButton]]:
    """The channel list button of the force-join settings field list."""
    if (sec_id, sub_id) != (SETTINGS_SECTION, SETTINGS_SUB):
        return []
    return [[_button("📢 کانال‌ها", f"{ROOT}:{'r' if for_reseller else 'a'}:l")]]


def _mark(channel: dict) -> str:
    return "🔒" if channel.get("required", True) else "🔓"


def list_view(actor: Actor, channels: list[dict]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button(f"{_mark(channel)} {edits.channel_label(channel)}", actor.data("i", edits.channel_key(channel)))]
        for channel in channels
    ]
    if len(channels) < edits.MAX_CHANNELS:
        rows.append([_button("➕ افزودن کانال", actor.data("n"))])
    rows.append([kb.back_button(None, actor.settings_back)])
    body = f"{LIST_HINT}\n🔒 اجباری · 🔓 اختیاری" if channels else EMPTY_LIST
    return f"{TITLE}\n{body}", _markup(rows)


def _details(channel: dict) -> str:
    required = channel.get("required", True)
    return "\n".join(
        [
            f"شناسه: <code>{html.escape(str(channel.get('id') or ''))}</code>",
            f"عنوان دکمه: {html.escape(str(channel.get('title') or '— (متن پیش‌فرض)'))}",
            f"لینک دعوت: <code>{html.escape(str(channel.get('link') or '—'))}</code>",
            f"عضویت: {'اجباری 🔒' if required else 'اختیاری 🔓 (فقط دکمه‌اش نمایش داده می‌شود)'}",
        ]
    )


def item_view(actor: Actor, channel: dict, *, count: int, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    key = edits.channel_key(channel)
    required = channel.get("required", True)
    rows = [
        [_button("🔓 اختیاری کن" if required else "🔒 اجباری کن", actor.data("e", key, "0" if required else "1"))],
        [_button(f"✏️ {label}", actor.data("t", key, code)) for code, (label, _prompt) in FIELDS.items()],
    ]
    if count > 1:
        rows.append([_button("⬆️ بالاتر", actor.data("o", key, "u")), _button("⬇️ پایین‌تر", actor.data("o", key, "d"))])
    rows.append([_button("🗑 حذف", actor.data("x", key))])
    rows.append([kb.back_button(None, actor.data("l"))])
    head = f"{html.escape(notice)}\n\n" if notice else ""
    return f"{head}📢 <b>{html.escape(edits.channel_label(channel))}</b>\n{_details(channel)}", _markup(rows)


def confirm_view(actor: Actor, channel: dict) -> tuple[str, InlineKeyboardMarkup]:
    key = edits.channel_key(channel)
    rows = [[_button("🗑 بله، حذف شود", actor.data("X", key))], [kb.back_button(None, actor.data("i", key))]]
    return DELETE_CONFIRM.format(label=html.escape(edits.channel_label(channel))), _markup(rows)


def view_for(actor: Actor, channels: list[dict], key: str, *, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    channel = edits.find_channel(channels, key)
    return item_view(actor, channel, count=len(channels), notice=notice) if channel else list_view(actor, channels)


async def _ask(
    callback: CallbackQuery,
    state: FSMContext,
    actor: Actor,
    *,
    pending: dict,
    prompt: str,
    back: str,
    quick: tuple[QuickAnswer, ...] = (),
) -> None:
    await state.update_data({_STATE_KEY: pending})
    await ask_text(
        callback,
        state,
        prompt=f"{TITLE}\n{html.escape(prompt)}",
        cancel_code=_CANCEL_CODES[actor.audience],
        fsm_state=actor.input_state,
        edit=True,
        return_to=back,
        quick=quick,
    )


async def _change(session: AsyncSession, actor: Actor, view: str, key: str, arg: str) -> list[dict]:
    if view == "e" and arg in {"0", "1"}:
        return await edits.set_required(session, actor.shop_id, key, on=arg == "1")
    if view == "o" and arg in {"u", "d"}:
        return await edits.move_channel(session, actor.shop_id, key, up=arg == "u")
    if view == "X":
        return await edits.delete_channel(session, actor.shop_id, key)
    raise ValueError(feedback.INVALID)


async def _screen(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, parts: list[str]
) -> tuple[str, InlineKeyboardMarkup] | None:
    """The screen a callback leads to; None when it opened a text prompt instead."""
    view = parts[2]
    key = parts[3] if len(parts) > 3 else ""
    arg = parts[4] if len(parts) > 4 else ""
    if view not in VIEWS:
        raise ValueError(feedback.INVALID)
    channels = await edits.list_channels(session, actor.shop_id)
    if view == "l":
        return list_view(actor, channels)
    if view == "n":
        if len(channels) >= edits.MAX_CHANNELS:
            raise ValueError(edits.FULL_LIST)
        await _ask(callback, state, actor, pending={"add": True}, prompt=ADD_PROMPT, back=actor.data("l"))
        return None
    channel = edits.find_channel(channels, key)
    if channel is None:
        return list_view(actor, channels)
    if view == "i":
        return item_view(actor, channel, count=len(channels))
    if view == "x":
        return confirm_view(actor, channel)
    if view == "t" and arg in FIELDS:
        await _ask(
            callback, state, actor, pending={"key": key, "field": arg}, prompt=FIELDS[arg][1],
            back=actor.data("i", key), quick=FIELD_QUICK[arg],
        )
        return None
    channels = await _change(session, actor, view, key, arg)
    return list_view(actor, channels) if view == "X" else view_for(actor, channels, key)


async def handle_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 3:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        screen = await _screen(callback, session, state, actor, parts)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer()
    if screen is not None and callback.message:
        await safe_edit_text(callback.message, screen[0], reply_markup=screen[1])


async def _clear(state: FSMContext) -> None:
    await state.set_state(None)
    await state.update_data({_STATE_KEY: None})


async def _accept(session: AsyncSession, actor: Actor, pending: dict, text: str) -> tuple[str, InlineKeyboardMarkup]:
    """Save one typed value and return the screen to show."""
    if pending.get("add"):
        channels, key = await edits.add_channel(session, actor.shop_id, text)
        return view_for(actor, channels, key, notice=ADDED)
    key = str(pending.get("key") or "")
    if pending.get("field") == "n":
        channels = await edits.set_title(session, actor.shop_id, key, text)
    elif pending.get("field") == "k":
        channels = await edits.set_link(session, actor.shop_id, key, text)
    else:
        raise ValueError(feedback.INVALID)
    return view_for(actor, channels, key, notice=feedback.SAVED_WITH_ICON)


async def handle_message(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    text = (message.text or "").strip()
    if not pending:
        await state.set_state(None)
        return
    if kb.is_cancel_text(text):
        await delete_user_message(message)
        await _clear(state)
        channels = await edits.list_channels(session, actor.shop_id)
        screen = view_for(actor, channels, str(pending.get("key") or ""))
        await finish_text_step(message, state, text=screen[0], inline=screen[1])
        return
    try:
        screen = await _accept(session, actor, pending, text)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    await _clear(state)
    await finish_text_step(message, state, text=screen[0], inline=screen[1])


# --- Owner (main bot channels) ---------------------------------------------------------------
_OWNER = Actor(audience="a", shop_id=None)


@owner_router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def owner_channels(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    await handle_callback(callback, session, state, _OWNER)


@owner_router.message(OwnerForceJoinInput.value)
async def owner_channel_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await handle_message(message, session, state, _OWNER)


# --- Shop (each shop bot's own channels) ------------------------------------------------------
async def _shop_actor(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Actor | None:
    shop_id = await shop_settings_shop_id(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return Actor(audience="r", shop_id=shop_id) if shop_id else None


@shop_router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def shop_channels(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await callback.answer(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)
        return
    await handle_callback(callback, session, state, actor)


@shop_router.message(ShopForceJoinInput.value)
async def shop_channel_input(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await state.clear()
        await message.answer(feedback.NO_SHOP_SETTINGS_ACCESS)
        return
    await handle_message(message, session, state, actor)
