"""A staff answer with formatting or a file, as the customer receives it.

A plain answer goes as the «💬 پاسخ پشتیبانی» rich card. An answer that carries formatting (bold,
links, premium emoji) or a photo or file cannot fit that card, so it goes as an HTML message, or as
the photo or file with the same text as its caption. Formatting is the Telegram HTML that Telegram
itself produced from the staff member's message; the subject the customer typed is escaped.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, Message

from app.services.tickets import TicketAttachment

PHOTO = "photo"
CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096


@dataclass(frozen=True, slots=True)
class StaffAnswer:
    """What a staff answer holds besides its plain text."""

    body: str
    body_html: str | None = None
    attachment: TicketAttachment | None = None

    @property
    def needs_message(self) -> bool:
        """True when the answer cannot be shown as the plain rich card."""
        return bool(self.body_html) or self.attachment is not None


def answer_text(ticket_id: int, subject: str | None, answer: StaffAnswer, *, limit: int) -> str:
    """The customer's HTML text; falls back to the escaped plain text when the formatted one is too long."""
    head = f"💬 <b>پاسخ پشتیبانی</b> · تیکت #{int(ticket_id)}\n📝 {html.escape(subject or '—')}"
    body = answer.body_html or html.escape(answer.body)
    text = f"{head}\n\n<blockquote>{body}</blockquote>"
    if len(text) <= limit:
        return text
    room = max(0, limit - len(head) - 40)
    return f"{head}\n\n<blockquote>{html.escape(answer.body[:room])}…</blockquote>"


async def send_staff_answer(
    bot: Bot, chat_id: int, *, ticket_id: int, subject: str | None, answer: StaffAnswer,
    markup: InlineKeyboardMarkup | None,
) -> Message:
    attachment = answer.attachment
    if attachment is None:
        text = answer_text(ticket_id, subject, answer, limit=TEXT_LIMIT)
        return await bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    caption = answer_text(ticket_id, subject, answer, limit=CAPTION_LIMIT)
    if attachment.kind == PHOTO:
        return await bot.send_photo(chat_id, attachment.file_id, caption=caption, reply_markup=markup, parse_mode="HTML")
    return await bot.send_document(chat_id, attachment.file_id, caption=caption, reply_markup=markup, parse_mode="HTML")
