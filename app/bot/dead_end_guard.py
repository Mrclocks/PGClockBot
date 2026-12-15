"""No reply leaves the person without a way on: a buttonless answer gets «بازگشت».

Many handlers answer a wrong input or a refusal with a plain text («عدد معتبر بفرستید»,
«یافت نشد»). The chat cleanup then removes the prompt above it, so the person is left with a
message that has no button at all. Rather than relying on every one of those answers to build a
keyboard, this guard watches each update in a private chat: when the bot's text answers in that
chat carried no buttons at all, the last of them gets one «بازگشت» button when the update ends.

Where it leads, most specific first:

- a typed-input step (``nav_input.ask_text``) that is still open: its cancel, which reopens the
  screen the step was opened from, so the person can start the step again and fix the input;
- a tapped panel whose history is known: the screen that panel showed before the tap (only
  read-only screens are recorded, so replaying one never repeats an action);
- otherwise the main menu, which also clears any half-finished input.

Records (deliveries, configs, payment results) are left exactly as they were sent.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from aiogram import BaseMiddleware, Bot
from aiogram.client.session.middlewares.base import NextRequestMiddlewareType
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.methods import EditMessageReplyMarkup, EditMessageText, SendMessage, SendRichMessage, TelegramMethod
from aiogram.types import (
    CallbackQuery,
    ForceReply,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
    Update,
)

from app.bot import keyboards as kb
from app.bot.admin_menu_entries import MAIN_MENU_CALLBACK
from app.bot.chat_cleanup import is_kept
from app.bot.panel_history import panel_history, panel_key
from app.services.chat_records import is_keeping

logger = logging.getLogger(__name__)

TEXT_SENDS = (SendMessage, SendRichMessage)
# Callback data is at most 64 bytes; a recorded screen longer than that is not reused.
CALLBACK_DATA_LIMIT = 64

ChatKey = tuple[int, int]
Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


@dataclass(slots=True)
class Answers:
    """What the bot showed in the update's own private chat."""

    bot_id: int
    chat_id: int
    has_buttons: bool = False
    # The last text message sent or edited without any button, still a candidate for «بازگشت».
    bare_id: int | None = None


_answers: ContextVar[Answers | None] = ContextVar("dead_end_answers", default=None)


@contextmanager
def watching_answers(bot_id: int, chat_id: int) -> Iterator[Answers]:
    """Note the bot's answers in this chat; a nested update (a replayed screen) joins the outer one."""
    current = _answers.get()
    if current is not None:
        yield current
        return
    token = _answers.set(Answers(bot_id=bot_id, chat_id=chat_id))
    try:
        yield _answers.get()
    finally:
        _answers.reset(token)


def has_buttons(markup: Any) -> bool:
    """True for any markup the person can tap or answer."""
    if isinstance(markup, InlineKeyboardMarkup):
        return any(row for row in markup.inline_keyboard)
    return isinstance(markup, (ReplyKeyboardMarkup, ForceReply))


def _chat_id(method: TelegramMethod[Any]) -> int | None:
    try:
        return int(getattr(method, "chat_id", None))
    except (TypeError, ValueError):
        return None


def note_request(answers: Answers, bot_id: int, method: TelegramMethod[Any], result: Any) -> None:
    """Record one finished request of this update."""
    if bot_id != answers.bot_id or _chat_id(method) != answers.chat_id:
        return
    if isinstance(method, EditMessageReplyMarkup):
        if has_buttons(method.reply_markup):
            answers.has_buttons = True
        return
    if not isinstance(method, (*TEXT_SENDS, EditMessageText)):
        # A photo, file or other media answer is a record or a screen of its own.
        if has_buttons(getattr(method, "reply_markup", None)):
            answers.has_buttons = True
        return
    if has_buttons(method.reply_markup):
        answers.has_buttons = True
        return
    message_id = result.message_id if isinstance(result, Message) else getattr(method, "message_id", None)
    if message_id is None or is_keeping() or is_kept((answers.bot_id, answers.chat_id), int(message_id)):
        return
    answers.bare_id = int(message_id)


async def watch_requests(make_request: NextRequestMiddlewareType[Any], bot: Bot, method: TelegramMethod[Any]) -> Any:
    """Bot session middleware feeding ``note_request``."""
    result = await make_request(bot, method)
    answers = _answers.get()
    if answers is not None:
        note_request(answers, int(bot.id), method, result)
    return result


def install_dead_end_guard(bot: Bot) -> Bot:
    bot.session.middleware(watch_requests)
    return bot


def _private_chat(event: TelegramObject) -> int | None:
    if not isinstance(event, Update):
        return None
    message = event.message
    if message is None and isinstance(event.callback_query, CallbackQuery):
        tapped = event.callback_query.message
        message = tapped if isinstance(tapped, Message) else None
    if message is None or message.chat.type != "private":
        return None
    return int(message.chat.id)


def _panel_before_tap(bot: Bot, event: Update) -> str | None:
    """The read-only screen the tapped panel showed before this tap, if the history knows it."""
    callback = event.callback_query
    if callback is None or not isinstance(callback.message, Message):
        return None
    history = panel_history.get(panel_key(bot, callback.message))
    if history is None:
        return None
    screens = [shown.data for shown in history.shown if shown.data != callback.data]
    target = screens[-1] if screens else history.exit
    if target and len(target.encode()) <= CALLBACK_DATA_LIMIT:
        return target
    return None


async def back_target(state: FSMContext | None, before_tap: str | None) -> str:
    """Where the added «بازگشت» leads (see the module docstring)."""
    # Local import: nav_input reaches app.services.delivery, which imports app.bot while this
    # package is still loading.
    from app.bot.nav_input import CANCEL_CODE_KEY, CANCEL_REGISTRY, cancel_callback

    if state is not None and await state.get_state() is not None:
        code = (await state.get_data()).get(CANCEL_CODE_KEY)
        if code and str(code) in CANCEL_REGISTRY:
            return cancel_callback(str(code))
    return before_tap or MAIN_MENU_CALLBACK


async def add_back_button(bot: Bot, answers: Answers, target: str) -> None:
    markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, target)]])
    try:
        await bot.edit_message_reply_markup(chat_id=answers.chat_id, message_id=answers.bare_id, reply_markup=markup)
    except TelegramAPIError:
        # The message was already deleted or replaced by the handler; nothing is left to fix.
        logger.debug("could not add a back button to a buttonless answer", exc_info=True)


class DeadEndGuardMiddleware(BaseMiddleware):
    """Per update in a private chat: a buttonless answer gets «بازگشت» (see the module docstring)."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        bot: Bot | None = data.get("bot")
        chat_id = _private_chat(event)
        if bot is None or chat_id is None or _answers.get() is not None:
            return await handler(event, data)
        before_tap = _panel_before_tap(bot, event)
        with watching_answers(int(bot.id), chat_id) as answers:
            result = await handler(event, data)
        # A handler may keep the message only after editing it (a closed checkout is a payment record).
        if (
            answers.bare_id is not None
            and not answers.has_buttons
            and not is_kept((answers.bot_id, answers.chat_id), answers.bare_id)
        ):
            await add_back_button(bot, answers, await back_target(data.get("state"), before_tap))
        return result
