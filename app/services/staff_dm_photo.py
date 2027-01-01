"""The photo of a message staff send to one customer.

The photo carries the message as its caption, which Telegram keeps shorter than a message. It is never stored here:
once Telegram has it, the ticket of the message keeps its file id, as it does for a customer's own photo.
"""

from __future__ import annotations

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TicketMessage
from app.services.numbers import to_fa_digits
from app.services.ticket_answer_message import PHOTO, AnswerUpload, sent_attachment
from app.services.ticket_web_answers import UPLOAD_MAX, answer_upload
from app.services.tickets import record_delivery

# Leaves room for the header («پیام پشتیبانی» and who wrote) inside Telegram's 1024 characters.
CAPTION_TEXT_MAX = 900
NOT_A_PHOTO = f"فقط عکس (JPG، PNG، WEBP) تا {to_fa_digits(UPLOAD_MAX // (1024 * 1024))} مگابایت فرستاده می‌شود"
TEXT_TOO_LONG = f"متن همراه عکس حداکثر {to_fa_digits(CAPTION_TEXT_MAX)} نویسه است"


def checked_photo(data: bytes, *, name: str | None) -> AnswerUpload:
    """The uploaded photo, recognised by its first bytes; ``ValueError`` for anything else."""
    try:
        upload = answer_upload(data, name=name)
    except ValueError:
        raise ValueError(NOT_A_PHOTO) from None
    if upload.kind != PHOTO:
        raise ValueError(NOT_A_PHOTO)
    return upload


async def send_photo_message(
    bot: Bot, session: AsyncSession, chat_id: int, *, caption: str, photo: AnswerUpload, markup: InlineKeyboardMarkup,
    ticket_id: int,
) -> None:
    """Send the photo with the message, then keep its file id on the ticket so the conversation shows it."""
    sent = await bot.send_photo(
        chat_id, BufferedInputFile(photo.data, filename=photo.name), caption=caption, parse_mode="HTML", reply_markup=markup
    )
    message_id = await session.scalar(
        select(TicketMessage.id).where(TicketMessage.ticket_id == ticket_id).order_by(TicketMessage.id).limit(1)
    )
    if message_id is not None:
        await record_delivery(session, int(message_id), sent.message_id, attachment=sent_attachment(sent, photo))
