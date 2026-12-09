"""Staff answers written outside Telegram (web panel, Mini App): light formatting and an uploaded file.

Telegram formats an answer typed in the bot by itself. A browser sends plain text, so a few marks
are understood instead: ``**bold**``, ``__italic__``, ```code``` and ``[label](https://link)``. The
text is escaped first and only those marks become tags, so customer-visible HTML never carries
anything else; a result whose tags would not nest cleanly is dropped for the plain text.

An uploaded file is checked by its first bytes, not by the name or type the browser claims, and only
a photo, PDF or UTF-8 text file is sent.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import PurePath

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Ticket, TicketMessage
from app.services.customer_support import DOCUMENT, PHOTO
from app.services.ticket_answer_message import AnswerUpload, StaffAnswer
from app.services.ticket_answers import answer_ticket

UPLOAD_MAX = 10 * 1024 * 1024
NAME_MAX = 100
BAD_FILE = "فقط عکس (JPG، PNG، WEBP)، PDF یا فایل متنی تا ۱۰ مگابایت فرستاده می‌شود"

_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.S)
_ITALIC = re.compile(r"__(?=\S)(.+?)(?<=\S)__", re.S)
_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\[\]\n]{1,200})\]\((https?://[^\s()]{1,500})\)")
_TAG = re.compile(r"<(/?)([a-z]+)[^>]*>")


def _is_nested(markup: str) -> bool:
    stack: list[str] = []
    for closing, name in _TAG.findall(markup):
        if not closing:
            stack.append(name)
        elif not stack or stack.pop() != name:
            return False
    return not stack


def light_markup(text: str) -> tuple[str, str | None]:
    """The text without marks, and its Telegram HTML (None when it has no marks or they do not nest)."""
    plain = _LINK.sub(r"\1 (\2)", text)
    for pattern in (_BOLD, _ITALIC, _CODE):
        plain = pattern.sub(r"\1", plain)
    marked = html.escape(text, quote=True)
    marked = _CODE.sub(r"<code>\1</code>", marked)
    marked = _LINK.sub(r'<a href="\2">\1</a>', marked)
    marked = _BOLD.sub(r"<b>\1</b>", marked)
    marked = _ITALIC.sub(r"<i>\1</i>", marked)
    if marked == html.escape(text, quote=True) or not _is_nested(marked):
        return text, None
    return plain, marked


def _kind(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n"):
        return PHOTO
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return PHOTO
    if data.startswith(b"%PDF-"):
        return DOCUMENT
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return DOCUMENT if b"\x00" not in data else None


def _safe_name(name: str | None, kind: str) -> str:
    base = PurePath((name or "").replace("\\", "/")).name.strip() or ("photo" if kind == PHOTO else "file")
    return "".join(ch for ch in base if ch.isprintable())[:NAME_MAX] or "file"


def answer_upload(data: bytes, *, name: str | None) -> AnswerUpload:
    """The uploaded file as something to send; raises ``ValueError`` for an empty, large or unknown file."""
    if not data or len(data) > UPLOAD_MAX:
        raise ValueError(BAD_FILE)
    kind = _kind(data)
    if kind is None:
        raise ValueError(BAD_FILE)
    return AnswerUpload(data, _safe_name(name, kind), kind)


@dataclass(frozen=True, slots=True)
class WebAnswer:
    """A staff answer as a browser form or the Mini App sends it."""

    text: str
    file_data: bytes | None = None
    file_name: str | None = None


def staff_answer_of(web: WebAnswer) -> StaffAnswer:
    """The answer to save and send; raises ``ValueError`` for a file that is not allowed."""
    plain, marked = light_markup((web.text or "").replace("\r\n", "\n").strip())
    upload = answer_upload(web.file_data, name=web.file_name) if web.file_data else None
    return StaffAnswer(plain, marked, upload=upload)


async def answer_from_web(
    bot: Bot, session: AsyncSession, ticket: Ticket, web: WebAnswer, *, sender_tg: int, actor_name: str | None
) -> bool:
    """Save and send a staff answer written in a browser; returns whether it reached the customer.

    Raises ``ValueError`` for an empty or long answer, a file that is not allowed, or a closed ticket.
    """
    saved = await answer_ticket(bot, session, ticket, staff_answer_of(web), sender_tg=sender_tg, actor_name=actor_name)
    delivered = await session.scalar(select(TicketMessage.customer_message_id).where(TicketMessage.id == saved.id))
    return delivered is not None
