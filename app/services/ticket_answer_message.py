"""A staff answer as the customer receives it.

The customer's notice names the ticket and its subject; the answer itself, with the formatting
staff gave it, is read in the ticket's conversation screen. A photo or file staff sent goes as
that photo or file, with the same ticket line as its caption, so the customer has the file itself.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, Message

from app.services.tickets import TicketAttachment

PHOTO = "photo"
# Keeps the caption inside Telegram's 1024 characters even when every subject character is escaped.
SUBJECT_ROOM = 150


@dataclass(frozen=True, slots=True)
class AnswerUpload:
    """A file staff uploaded from a browser; Telegram gives it a file id once it is sent."""

    data: bytes
    name: str
    kind: str


@dataclass(frozen=True, slots=True)
class StaffAnswer:
    """What a staff answer holds besides its plain text."""

    body: str
    body_html: str | None = None
    attachment: TicketAttachment | None = None
    upload: AnswerUpload | None = None

    @property
    def needs_message(self) -> bool:
        """True when the answer carries a file, which goes as itself instead of the rich card."""
        return self.attachment is not None or self.upload is not None


def answer_caption(ticket_id: int, subject: str | None) -> str:
    """The file's caption: which ticket and its subject (escaped); the answer is read in the conversation."""
    return f"💬 <b>پاسخ پشتیبانی</b> · تیکت #{int(ticket_id)}\n📝 {html.escape((subject or '—')[:SUBJECT_ROOM])}"


async def send_staff_answer(
    bot: Bot, chat_id: int, *, ticket_id: int, subject: str | None, answer: StaffAnswer,
    markup: InlineKeyboardMarkup | None,
) -> Message:
    """Send the answer's file to the customer; raises ``ValueError`` for an answer without one."""
    file, kind = _file_of(answer)
    if file is None:
        raise ValueError("answer has no file")
    caption = answer_caption(ticket_id, subject)
    if kind == PHOTO:
        return await bot.send_photo(chat_id, file, caption=caption, reply_markup=markup, parse_mode="HTML")
    return await bot.send_document(chat_id, file, caption=caption, reply_markup=markup, parse_mode="HTML")


def _file_of(answer: StaffAnswer) -> tuple[str | BufferedInputFile | None, str | None]:
    if answer.upload is not None:
        return BufferedInputFile(answer.upload.data, filename=answer.upload.name), answer.upload.kind
    if answer.attachment is not None:
        return answer.attachment.file_id, answer.attachment.kind
    return None, None


def sent_attachment(sent: Message, upload: AnswerUpload) -> TicketAttachment | None:
    """The uploaded file as the ticket keeps it: the file id Telegram gave the message that carried it."""
    if sent.photo:
        photo = sent.photo[-1]
        return TicketAttachment(photo.file_id, upload.kind, upload.name, int(photo.file_size or len(upload.data)))
    if sent.document is not None:
        return TicketAttachment(sent.document.file_id, upload.kind, upload.name, len(upload.data))
    return None
