"""A staff notice built once as rows, shown as a Telegram rich message or as the HTML card.

Order, payment, ticket and billing notices are a title, a list of «label: value» rows and a few
notes. Building them as :class:`NoticeRow` values gives both forms from the same data: the rich
message (one table, the receipt photo under the title) and the HTML card that goes out where
Telegram refuses a rich message. Rows hold plain text; the HTML form escapes it, and rich blocks
never parse it, so a customer's name can never become markup in either form.
"""

from __future__ import annotations

import html
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot
from aiogram.client.default import Default
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockSectionHeading,
    InputRichMessage,
    Message,
)

from app.db.models import BotUser
from app.services.delivery_card import right_to_left_lines
from app.services.formatting import format_message, info_block, kv_line
from app.services.rich_report import TITLE_SIZE, CopyItem, RichValue, Verbatim, copy_button_rows, edge_aligned_table
from app.services.platform_identity import deliverable_telegram_id
from app.services.rich_text import visible_text

logger = logging.getLogger(__name__)

@dataclass(frozen=True, slots=True)
class NoticeRow:
    """One «label: value» row in plain text.

    ``verbatim`` keeps a name or free text as written (no Persian digits); ``code`` shows the value
    as code and gives the rich card a copy button for it; ``ltr`` keeps a Latin value (a username, a Telegram id) in its own left-to-right run.
    """

    icon: str
    label: str
    value: str
    verbatim: bool = False
    code: bool = False
    ltr: bool = False

    def html(self) -> str:
        shown = html.escape(self.value)
        return kv_line(self.icon, self.label, f"<code>{shown}</code>" if self.code else shown)

    def rich(self) -> tuple[str, RichValue]:
        label = f"{self.icon} {self.label}"
        if self.verbatim or self.code or self.ltr:
            return label, Verbatim(self.value, code=self.code, ltr=self.ltr)
        return label, self.value


def customer_rows(user: BotUser | None, telegram_id: int | None = None) -> list[NoticeRow]:
    """Who the report is about: name, @username and numeric Telegram id, each on its own row.

    Built from the user row as plain text, so a customer's name can never break the staff
    message. The @username and the id are copyable; a synthetic placeholder id is not shown.
    """
    name = (getattr(user, "full_name", None) or "").strip()
    username = (getattr(user, "username", None) or "").strip().lstrip("@")
    raw = telegram_id if telegram_id else getattr(user, "telegram_id", None)
    tid = deliverable_telegram_id(raw) if raw else None
    if name:
        rows = [NoticeRow("👤", "کاربر", name, verbatim=True)]
    elif username:
        rows = [NoticeRow("👤", "کاربر", f"@{username}", code=True, ltr=True)]
    else:
        rows = [NoticeRow("👤", "کاربر", str(tid) if tid else "—", code=bool(tid), ltr=bool(tid))]
    if username and name:
        rows.append(NoticeRow("🔗", "یوزرنیم", f"@{username}", code=True, ltr=True))
    if tid:
        rows.append(NoticeRow("🆔", "آیدی", str(tid), code=True, ltr=True))
    return rows


def rows_html(rows: Sequence[NoticeRow]) -> list[str]:
    return [row.html() for row in rows]


@dataclass(slots=True)
class NoticeCard:
    """A title, its rows, then notes (Telegram HTML) shown under the table; ``photo`` is a file id."""

    title: str
    rows: list[NoticeRow]
    notes: list[str] = field(default_factory=list)
    photo: str | None = None

    def text(self) -> str:
        body = info_block(rows_html(self.rows))
        notes = [note.strip() for note in self.notes if note and note.strip()]
        if notes:
            body = "\n\n".join([body, *notes]) if body else "\n\n".join(notes)
        return format_message(self.title, body)

    def rich(self) -> InputRichMessage:
        blocks: list[Any] = [InputRichBlockSectionHeading(text=self.title, size=TITLE_SIZE)]
        if self.photo:
            blocks.append(InputRichBlockPhoto(photo=InputMediaPhoto(media=self.photo)))
        if self.rows:
            blocks.append(edge_aligned_table([row.rich() for row in self.rows]))
            blocks.extend(copy_button_rows([CopyItem(row.label, row.value) for row in self.rows if row.code]))
        blocks.extend(note_paragraph(note) for note in self.notes if note and visible_text(note))
        return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


async def rich_unless_refused(
    bot: Bot, chat_id: int, rich: InputRichMessage, markup: InlineKeyboardMarkup | None
) -> Message | None:
    """The sent rich message, or None when Telegram refuses it and the text should go instead.

    Any other error is raised: the message may be in the chat, so it is not sent again as text.
    """
    try:
        return await bot.send_rich_message(chat_id=chat_id, rich_message=rich, reply_markup=markup)
    except TelegramBadRequest:
        logger.warning("rich notice refused chat_id=%s; sending the text", chat_id, exc_info=True)
        return None


async def send_notice_card(
    bot: Bot, chat_id: int, card: NoticeCard, *, markup: InlineKeyboardMarkup | None = None
) -> Message:
    """One chat gets ``card`` as a rich message, or as its HTML text where Telegram refuses rich."""
    message = await rich_unless_refused(bot, chat_id, card.rich(), markup)
    return message or await bot.send_message(chat_id, card.text(), reply_markup=markup, parse_mode="HTML")


def note_paragraph(note_html: str) -> InputRichBlockParagraph:
    """A Telegram-HTML note as a plain paragraph; every line starts right to left."""
    return InputRichBlockParagraph(text=right_to_left_lines(visible_text(note_html)))


def rich_to_json(rich: InputRichMessage) -> str:
    """The rich message as JSON, to rebuild it later for an edit of the same message."""
    return json.dumps(_without_defaults(rich.model_dump(exclude_none=True)), ensure_ascii=False)


def rich_from_json(raw: str | None) -> InputRichMessage | None:
    """The rich message stored by :func:`rich_to_json`, or None when there is none or it no longer parses."""
    if not raw:
        return None
    try:
        return InputRichMessage.model_validate_json(raw)
    except ValueError:
        logger.warning("stored rich message does not parse", exc_info=True)
        return None


def _without_defaults(value: Any) -> Any:
    """Drop aiogram's unset-default markers, which are not JSON and mean «not given»."""
    if isinstance(value, dict):
        return {key: _without_defaults(item) for key, item in value.items() if not isinstance(item, Default)}
    if isinstance(value, list):
        return [_without_defaults(item) for item in value]
    return value
