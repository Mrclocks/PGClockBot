"""What stays on screen in a private chat, decided once for every message the bot sends.

The person sees one bottom keyboard, one live panel and the messages worth keeping:

- **Keyboard.** Only a main menu keyboard (``keyboard_guard``) is ever sent. Sending the same
  keyboard the chat already shows is pointless, so the keyboard is dropped from that message;
  a home that must re-attach it (``/start``, «شروع مجدد», leaving the customer preview) runs in
  ``fresh_keyboard()``. When a new keyboard message is sent the older ones are deleted, so
  exactly one message carries the menu.
- **Temporary by default.** Every other message the bot sends or edits in the chat of the
  current update, and everything the person sends there (text, photo, file, contact), is temporary. When an update shows
  something, the temporary messages from earlier updates are deleted.
- **Records stay.** Deliveries, configs, credentials, payment results and backups are sent
  inside ``chat_records.keep_sent()``; ``chat_cleanup.keep_message`` keeps a panel that turned
  into one (a payment confirmation). Since nothing clears a record, it carries a red «🗑 حذف پیام»
  (the «دکمهٔ حذف زیر پیام‌های ماندگار» switch). Staff notices and review items (a receipt waiting for
  approval) are records too, because they land in the update's own chat when the Owner buys
  for themself.

Messages sent to other chats (staff notices, a customer's delivery approved by staff) are left
alone. The «پاک‌سازی خودکار صفحهٔ ربات» switch turns deleting off; the keyboard rule stays.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from aiogram import BaseMiddleware, Bot
from aiogram.client.session.middlewares.base import NextRequestMiddlewareType
from aiogram.methods import (
    EditMessageCaption,
    EditMessageMedia,
    EditMessageReplyMarkup,
    EditMessageText,
    SendAnimation,
    SendAudio,
    SendDocument,
    SendMessage,
    SendPhoto,
    SendRichMessage,
    SendVideo,
    SendVoice,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    ForceReply,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    TelegramObject,
)

from app.bot import chat_cleanup
from app.bot.keyboard_guard import asks_for_chat, asks_for_contact, is_main_keyboard, keyboard_fingerprint
from app.bot.panel_back import BACK_LABEL_KEY
from app.bot.screen_settings import screen_settings
from app.services.chat_cleanup_config import is_chat_cleanup_on, is_record_delete_button_on
from app.services.chat_records import is_keeping
from app.services.button_styles import home_style
from app.services.main_menu_button import (
    MAIN_MENU_LABEL,
    has_decision_button,
    is_main_menu_suppressed,
    is_transient_text,
    main_menu_button,
    with_main_menu_button,
)
from app.services.notice_cleanup import is_delete_button_withheld, with_delete_button
from app.services.rich_text import button_display_text
from app.services.sender_settings import sending_bot_settings
from app.services.support_button import is_support_button, with_configured_support
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

HOME_LABEL_KEY = "btn_menu_home"

SEND_METHODS = (SendMessage, SendRichMessage, SendPhoto, SendDocument, SendVideo, SendAnimation, SendAudio, SendVoice)
EDIT_METHODS = (EditMessageText, EditMessageCaption, EditMessageMedia)
# Chats whose shown keyboard this process remembers; older ones simply get it sent again.
REMEMBERED_CHATS = 20_000

ChatKey = tuple[int, int]


@dataclass(slots=True)
class Turn:
    """One update in one private chat and the bot messages it showed."""

    key: ChatKey
    shown: set[int] = field(default_factory=set)
    skip_sweep: bool = False
    preserve_reminders: bool = False


_turn: ContextVar[Turn | None] = ContextVar("chat_screen_turn", default=None)
_fresh: ContextVar[bool] = ContextVar("chat_screen_fresh_keyboard", default=False)
# The keyboard each chat shows now, as a fingerprint.
_shown_keyboard: OrderedDict[ChatKey, str] = OrderedDict()


def current_turn() -> Turn | None:
    return _turn.get()


def skip_sweep() -> None:
    """Do not sweep other messages when this update ends (used by single-message delete buttons)."""
    active = _turn.get()
    if active is not None:
        active.skip_sweep = True


def preserve_reminders() -> None:
    """Leave notices and reminders untouched when this update ends (e.g. opening a panel from a notice)."""
    active = _turn.get()
    if active is not None:
        active.preserve_reminders = True


def keep_in_turn(message_id: int | None) -> None:
    """Keep ``message_id`` on screen when this update ends (e.g. a panel left above a prompt or a tapped notice)."""
    active = _turn.get()
    if active is not None and message_id is not None:
        active.shown.add(int(message_id))


@contextmanager
def turn(key: ChatKey | None) -> Iterator[Turn | None]:
    """Track the bot's messages in ``key`` for the length of one update (None: not tracked)."""
    token = _turn.set(Turn(key) if key is not None else None)
    try:
        yield _turn.get()
    finally:
        _turn.reset(token)


@contextmanager
def fresh_keyboard() -> Iterator[None]:
    """The menu keyboard sent inside this block is attached even if the chat already shows it."""
    token = _fresh.set(True)
    try:
        yield
    finally:
        _fresh.reset(token)


def private_chat_key(bot: Bot, chat_id: Any) -> ChatKey | None:
    """(bot id, chat id) when ``chat_id`` is a person's private chat (positive id)."""
    try:
        chat = int(chat_id)
        return (int(bot.id), chat) if chat > 0 else None
    except (TypeError, ValueError):
        return None


def _remember_keyboard(key: ChatKey, fingerprint: str | None) -> None:
    if fingerprint is None:
        _shown_keyboard.pop(key, None)
        return
    _shown_keyboard[key] = fingerprint
    _shown_keyboard.move_to_end(key)
    while len(_shown_keyboard) > REMEMBERED_CHATS:
        _shown_keyboard.popitem(last=False)


def shows_keyboard(bot: Bot, chat_id: Any, markup: Any) -> bool:
    """True when this chat already shows ``markup`` (as far as this process knows)."""
    key = private_chat_key(bot, chat_id)
    if key is None or not isinstance(markup, ReplyKeyboardMarkup) or _fresh.get():
        return False
    return _shown_keyboard.get(key) == keyboard_fingerprint(markup)


def keyboard_plan(key: ChatKey | None, markup: Any) -> tuple[bool, str | None]:
    """(keep the keyboard on this message, its fingerprint when it becomes the chat's keyboard)."""
    if key is None or not isinstance(markup, ReplyKeyboardMarkup):
        return True, None
    fingerprint = keyboard_fingerprint(markup)
    if asks_for_contact(markup) or asks_for_chat(markup):
        return True, fingerprint
    if not is_main_keyboard(markup):
        logger.warning("dropped a non-menu reply keyboard chat=%s first=%r", key[1], fingerprint[:60])
        return False, None
    if not _fresh.get() and _shown_keyboard.get(key) == fingerprint:
        return False, None
    return True, fingerprint


def _configured_back_labels() -> tuple[str, ...]:
    """This bot's «بازگشت» label, which an admin may have renamed, while an update is being handled."""
    ui = screen_settings()
    raw = (ui or {}).get(BACK_LABEL_KEY)
    return (button_display_text(raw),) if raw else ()


def configured_main_menu_button() -> InlineKeyboardButton:
    """«🏠 منوی اصلی» with this bot's home label and color; a record's button leaves the record in place."""
    ui = screen_settings()
    raw = (ui or {}).get(HOME_LABEL_KEY)
    label = button_display_text(raw).strip() if raw else ""
    return main_menu_button(label=label or MAIN_MENU_LABEL, style=home_style(ui), keep=is_keeping())


def _answers_another_message(method: TelegramMethod[Any]) -> bool:
    """A reply (such as a later receipt photo under its review card) belongs to the message it answers."""
    return getattr(method, "reply_to_message_id", None) is not None or getattr(method, "reply_parameters", None) is not None


def _ensure_main_menu_button(
    method: TelegramMethod[Any], *, original_markup: Any
) -> TelegramMethod[Any]:
    """Attach «🏠 منوی اصلی» to private-chat messages and notices that lack a back/home/cancel exit."""
    if is_main_menu_suppressed() or isinstance(original_markup, (ReplyKeyboardMarkup, ReplyKeyboardRemove, ForceReply)):
        return method
    if _answers_another_message(method):
        return method
    markup = getattr(method, "reply_markup", None)
    if isinstance(markup, InlineKeyboardMarkup):
        updated = with_main_menu_button(
            markup, back_labels=_configured_back_labels(), button=configured_main_menu_button()
        )
        return method if updated is markup else method.model_copy(update={"reply_markup": updated})
    if markup is not None or not isinstance(method, (SendMessage, SendPhoto)):
        return method
    text = getattr(method, "text", None)
    caption = getattr(method, "caption", None)
    if text is not None and is_transient_text(text):
        return method
    if text is None and caption is not None and is_transient_text(caption):
        return method
    return method.model_copy(update={"reply_markup": with_main_menu_button(None, button=configured_main_menu_button())})


async def _sending_bot_ui(bot: Bot) -> dict[str, str] | None:
    """Settings of ``bot``: the update's own when it is the bot handling the update, else looked up."""
    active = _turn.get()
    ui = screen_settings()
    if ui is not None and active is not None and active.key[0] == int(bot.id):
        return ui
    return await sending_bot_settings(int(bot.id))


async def _with_record_delete_button(bot: Bot, method: TelegramMethod[Any]) -> TelegramMethod[Any]:
    """A record stays through /start and the main menu, so it carries its own «🗑 حذف پیام».

    The sending bot's own switch decides; a bot without settings (the notification bot) answers no
    taps and gets no button. A review card and a reply under another message are left as they are.
    """
    markup = getattr(method, "reply_markup", None)
    if (
        not isinstance(markup, InlineKeyboardMarkup)
        or not markup.inline_keyboard
        or is_delete_button_withheld()
        or is_main_menu_suppressed()
        or has_decision_button(markup)
        or _answers_another_message(method)
    ):
        return method
    if not is_record_delete_button_on(await _sending_bot_ui(bot)):
        return method
    return method.model_copy(update={"reply_markup": with_delete_button(markup)})


async def _dress_support(bot: Bot, method: TelegramMethod[Any]) -> TelegramMethod[Any]:
    """Every «پشتیبانی» looks like the main-menu one of the bot sending it, notices from jobs included."""
    markup = getattr(method, "reply_markup", None)
    if not isinstance(markup, InlineKeyboardMarkup):
        return method
    if not any(is_support_button(b) for row in markup.inline_keyboard for b in row):
        return method
    ui = screen_settings()
    if ui is None:
        ui = await sending_bot_settings(int(bot.id))
    return method.model_copy(update={"reply_markup": with_configured_support(markup, ui)})


async def screen_requests(make_request: NextRequestMiddlewareType[Any], bot: Bot, method: TelegramMethod[Any]) -> Any:
    """Bot session middleware applying the rules above to every request."""
    if not isinstance(method, SEND_METHODS + EDIT_METHODS + (EditMessageReplyMarkup,)):
        return await make_request(bot, method)
    method = await _dress_support(bot, method)
    if isinstance(method, EditMessageReplyMarkup):
        return await make_request(bot, method)
    key = private_chat_key(bot, getattr(method, "chat_id", None))
    original_markup = getattr(method, "reply_markup", None)
    new_keyboard: str | None = None
    if isinstance(method, SEND_METHODS):
        keep_keyboard, new_keyboard = keyboard_plan(key, method.reply_markup)
        if not keep_keyboard:
            method = method.model_copy(update={"reply_markup": None})
        elif key is not None and isinstance(method.reply_markup, ReplyKeyboardRemove):
            _remember_keyboard(key, None)
    if key is not None:
        method = _ensure_main_menu_button(method, original_markup=original_markup)
        if is_keeping():
            method = await _with_record_delete_button(bot, method)
    result = await make_request(bot, method)
    if key is None:
        return result
    if isinstance(method, SEND_METHODS) and isinstance(result, Message):
        await _after_send(key, result, new_keyboard)
    elif isinstance(method, EDIT_METHODS):
        _after_edit(key, method)
    return result


async def _after_send(key: ChatKey, sent: Message, new_keyboard: str | None) -> None:
    active = _turn.get()
    if active is not None and active.key == key:
        active.shown.add(int(sent.message_id))
    if new_keyboard is not None:
        _remember_keyboard(key, new_keyboard)
        # The new keyboard message replaces the older ones; a delivery carrying it stays itself.
        await chat_cleanup.replace_carrier(sent, track=not is_keeping())
        return
    if is_keeping():
        chat_cleanup.mark_kept(key, int(sent.message_id))
    elif active is not None and active.key == key:
        chat_cleanup.note_id(key, int(sent.message_id))


def _after_edit(key: ChatKey, method: EditMessageText | EditMessageCaption | EditMessageMedia) -> None:
    """An edited message is on screen now, so the end of this update keeps it.

    Whether it is temporary does not change: a panel stays temporary, a notification that
    arrived on its own (a payment review, a ticket) stays until its own flow retires it.
    """
    active = _turn.get()
    if active is None or active.key != key or method.inline_message_id or method.message_id is None:
        return
    active.shown.add(int(method.message_id))


async def end_turn(bot: Bot, active: Turn | None) -> None:
    """The update showed something: delete the temporary messages of earlier updates."""
    if active is None or active.skip_sweep or not active.shown or not chat_cleanup.is_cleanup_on():
        return
    await chat_cleanup.sweep_except(
        bot, active.key, active.shown, include_reminders=not active.preserve_reminders
    )


async def _end_turn_quietly(bot: Bot, active: Turn | None) -> None:
    try:
        await end_turn(bot, active)
    except Exception:  # noqa: BLE001 - tidying the chat must never replace the handler's own outcome
        logger.warning("chat cleanup after an update failed", exc_info=True)


def install_screen_rules(bot: Bot) -> Bot:
    bot.session.middleware(screen_requests)
    return bot


def _update_key(bot: Bot | None, event: TelegramObject) -> tuple[ChatKey | None, Message | None]:
    """(the private chat of this update, the person's message when they sent one)."""
    if bot is None:
        return None, None
    message = getattr(event, "message", None)
    if isinstance(message, Message):
        chat = message.chat if message.chat.type == "private" else None
        return (private_chat_key(bot, chat.id) if chat else None), message
    callback = getattr(event, "callback_query", None)
    tapped = callback.message if isinstance(callback, CallbackQuery) else None
    if isinstance(tapped, Message) and tapped.chat.type == "private":
        return private_chat_key(bot, tapped.chat.id), None
    return None, None


class ChatScreenMiddleware(BaseMiddleware):
    """Per update: read this bot's cleanup switch, note what the person typed, then tidy up."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session = data.get("session")
        bot: Bot | None = data.get("bot")
        if session is None:
            return await handler(event, data)
        cleanup_on = is_chat_cleanup_on(await get_all_settings(session))
        key, message = _update_key(bot, event) if cleanup_on else (None, None)
        if key is not None:
            await chat_cleanup.load_before_update(session, key)
        with chat_cleanup.cleanup_switch(cleanup_on), turn(key) as active:
            if key is not None and message is not None:
                # Whatever the person sends (text, menu tap, photo, file, contact) is temporary; a handler keeps
                # what is worth keeping, such as a ticket's text or a payment receipt.
                chat_cleanup.note_id(key, int(message.message_id))
            try:
                return await handler(event, data)
            finally:
                # A handler that failed after showing something still leaves a tidy chat.
                if bot is not None:
                    await _end_turn_quietly(bot, active)
