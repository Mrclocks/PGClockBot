"""A ticket file opened from the ticket's screen, with «بازگشت» to that screen under it.

Opening a file sends it as a new message, and the chat cleanup retires the screen above it as it
does for any new panel, so the file needs its own way back. Its «بازگشت» draws the ticket's screen
again as a new message and removes the file: a photo cannot be edited into the text screen, and
editing it would leave the screen recorded under the photo's id.
"""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, Message

from app.bot import keyboards as kb

logger = logging.getLogger(__name__)

PHOTO = "photo"
CAPTION = "📎 تیکت #{ticket_id}"


def back_markup(back_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, back_data)]])


async def send_ticket_file(
    bot: Bot, chat_id: int, *, ticket_id: int, kind: str | None, file_id: str, back_data: str
) -> None:
    """Send the file with the ticket's number and «بازگشت» to its screen; raises ``TelegramAPIError``."""
    caption = CAPTION.format(ticket_id=int(ticket_id))
    markup = back_markup(back_data)
    if kind == PHOTO:
        await bot.send_photo(chat_id, file_id, caption=caption, reply_markup=markup)
    else:
        await bot.send_document(chat_id, file_id, caption=caption, reply_markup=markup)


def is_file_view(message: Message) -> bool:
    """True for a message that shows a file instead of text, such as an opened ticket file."""
    return not message.text and bool(message.photo or message.document)


async def drop_file_view(message: Message) -> None:
    """Remove the opened file once the screen is back; already gone is fine."""
    try:
        await message.delete()
    except TelegramAPIError:
        logger.debug("opened ticket file already gone", exc_info=True)
