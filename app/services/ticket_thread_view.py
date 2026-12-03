"""The customer's ticket thread as a rich message: status and subject, then the latest messages in order."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InputRichMessage

from app.db.models import Ticket, TicketMessage
from app.services.rich_report import RichSection, build_rich_report

THREAD_LIMIT = 10


def ticket_thread_rich(ticket: Ticket, messages: Sequence[TicketMessage], *, status_text: str) -> InputRichMessage:
    """``messages`` must already be the customer-visible ones; rich text is never parsed as markup."""
    lines = []
    for message in list(messages)[-THREAD_LIMIT:]:
        who = "پشتیبانی" if message.is_staff else "شما"
        clip = " 📎" if message.attachment_file_id else ""
        lines.append(f"{who}: {message.body or ''}{clip}")
    return build_rich_report(
        f"🎫 تیکت #{int(ticket.id)}",
        [RichSection(rows=[("وضعیت", status_text)]), RichSection(heading=ticket.subject or "—", lines=lines)],
    )
