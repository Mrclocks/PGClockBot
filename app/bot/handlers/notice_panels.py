"""Open a notice's screen in a panel under the notice, and close that panel again."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, Message

from app.bot.chat_cleanup import forget_single_message, preserving_reminders
from app.bot.chat_screen import keep_in_turn, preserve_reminders, skip_sweep
from app.bot.panel_history import panel_history, panel_key
from app.bot.screen_replay import ReplayAnswer, replay_screen, watching_replay
from app.services import bot_feedback_texts as feedback
from app.services.notice_links import NOTICE_CLOSE_CALLBACK, NOTICE_OPEN_PREFIX, opened_screen

logger = logging.getLogger(__name__)

router = Router(name="notice_panels")

OPENING_TEXT = "⏳ در حال باز کردن…"
CLOSED_TEXT = "بسته شد."


def _refusal(answers: list[ReplayAnswer]) -> ReplayAnswer | None:
    """The alert a screen raised instead of opening (no access, not found)."""
    return next((a for a in answers if a.show_alert and a.text), None)


def _toast(answers: list[ReplayAnswer]) -> str | None:
    return next((a.text for a in answers if a.text), None)


async def _mark_closed_in_place(bot: Bot, panel: Message) -> None:
    """Shorten an undeletable message in place (never send a new message as fallback)."""
    target = {"chat_id": panel.chat.id, "message_id": panel.message_id, "reply_markup": None}
    try:
        if panel.text is not None:
            await bot.edit_message_text(text=CLOSED_TEXT, **target)
            return
        try:
            await bot.edit_message_caption(caption=CLOSED_TEXT, **target)
            return
        except TelegramAPIError:
            await bot.edit_message_reply_markup(**target)
    except TelegramAPIError:
        logger.debug("notice panel not closed in place message=%s", panel.message_id, exc_info=True)


async def _remove_panel(bot: Bot, panel: Message) -> None:
    panel_history.forget(panel_key(bot, panel))
    forget_single_message(panel, bot=bot)
    try:
        await bot.delete_message(chat_id=panel.chat.id, message_id=panel.message_id)
    except TelegramAPIError:
        # Older than Telegram's delete window: leave a closed panel instead of a live one.
        logger.debug("notice panel not deleted message=%s", panel.message_id, exc_info=True)
        await _mark_closed_in_place(bot, panel)


@router.callback_query(F.data.startswith(NOTICE_OPEN_PREFIX))
async def open_notice_screen(callback: CallbackQuery, bot: Bot) -> None:
    screen = opened_screen(callback.data)
    notice = callback.message
    # A screen opens only in the person's own chat: under a message in a group or channel it would be shown to all.
    if screen is None or not isinstance(notice, Message) or notice.chat.type != ChatType.PRIVATE:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    # Opening a screen from a notice keeps that notice (and any other unread notices) on screen.
    preserve_reminders()
    keep_in_turn(notice.message_id)
    try:
        panel = await notice.reply(OPENING_TEXT, allow_sending_without_reply=True)
    except TelegramAPIError:
        logger.warning("notice panel not sent screen=%s", screen, exc_info=True)
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    panel_history.open_from_notice(panel_key(bot, panel))
    with preserving_reminders(), watching_replay() as replay:
        handled = await replay_screen(bot, user=callback.from_user, chat_id=panel.chat.id, data=screen, message=panel)
    refusal = _refusal(replay.answers)
    # A gate may refuse without a word (a platform screen on a shop bot), so only an edited panel counts.
    if handled and refusal is None and replay.was_edited(panel.chat.id, panel.message_id):
        await callback.answer(_toast(replay.answers))
        return
    skip_sweep()
    await _remove_panel(bot, panel)
    await callback.answer(refusal.text if refusal else feedback.INVALID, show_alert=True)


@router.callback_query(F.data == NOTICE_CLOSE_CALLBACK)
async def close_notice_panel(callback: CallbackQuery, bot: Bot) -> None:
    # Deleting one notice/panel must only affect that message, never sweep other notices.
    skip_sweep()
    await callback.answer()
    if isinstance(callback.message, Message):
        await _remove_panel(bot, callback.message)
