"""A support ticket as one screen, for staff or for its customer: a header, the chat, one page at a time.

The screen is a single Telegram HTML message the bot edits in place. Messages of one sender that
follow each other closely share one heading and one quote, the newest page comes first, and a
customer's files get numbers so the screen can offer one button per file. Everything a customer
or a staff member wrote is escaped here; this module never sends anything.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Ticket, TicketMessage, TicketStatus
from app.services.customer_order_view import jalali_time
from app.services.formatting import bot_user_ticket_who, format_uptime
from app.services.numbers import to_fa_digits
from app.services.ticket_scope import ticket_shop_clause

# Room for the header and footer inside Telegram's 4096-character message.
PAGE_CHARS = 2900
# A longer single message is cut on the screen; staff still have the whole text in the web panel.
LONG_TEXT = 1200
# A longer group is folded behind Telegram's expandable quote.
FOLD_TEXT = 500
# Messages of one sender closer than this share a heading.
GROUP_GAP = timedelta(minutes=10)
RULE = "━━━━━━━━━━━━"
QUEUE_LIMIT = 200

STATUS_LINE = {
    TicketStatus.OPEN.value: "🔴 منتظر پاسخ شما",
    TicketStatus.ANSWERED.value: "🟡 منتظر مشتری",
    TicketStatus.CLOSED.value: "⚪️ بسته",
}
COMPOSE_HINT = "✍️ <i>هرچه این‌جا بفرستید برای مشتری می‌رود؛ پیامی که با «!» شروع شود یادداشت داخلی است.</i>"
CUSTOMER_STATUS_LINE = {
    TicketStatus.OPEN.value: "⏳ در انتظار پاسخ پشتیبانی",
    TicketStatus.ANSWERED.value: "💬 پشتیبانی پاسخ داده است",
    TicketStatus.CLOSED.value: "⚪️ بسته",
}
CUSTOMER_COMPOSE_HINT = "✍️ <i>هر پیامی این‌جا بفرستید به همین تیکت اضافه می‌شود.</i>"
ATTACHMENT_LABEL = {"photo": "🖼 عکس"}
DEFAULT_ATTACHMENT_LABEL = "📎 فایل"


@dataclass(slots=True)
class ScreenFile:
    """A numbered file on the screen and the ticket message that holds it."""

    number: int
    message_id: int
    icon: str


@dataclass(slots=True)
class ConversationScreen:
    text: str
    page: int
    pages: int
    files: list[ScreenFile] = field(default_factory=list)


@dataclass(slots=True)
class _Item:
    message: TicketMessage
    line: str
    file: ScreenFile | None


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def message_html(message: TicketMessage) -> str:
    """The message's text for an HTML screen.

    A staff answer keeps the formatting Telegram produced for it while it is short; anything else,
    and every customer message, is the escaped plain text.
    """
    formatted = message.body_html if message.is_staff else None
    if formatted and len(formatted) <= LONG_TEXT:
        return formatted
    return html.escape(_clip((message.body or "").strip(), LONG_TEXT))


def _line(message: TicketMessage, file: ScreenFile | None) -> str:
    parts = []
    if message.attachment_file_id:
        label = ATTACHMENT_LABEL.get(message.attachment_kind or "", DEFAULT_ATTACHMENT_LABEL)
        parts.append(f"{label} {to_fa_digits(file.number)}" if file else label)
    text = message_html(message)
    if text:
        parts.append(text)
    return "\n".join(parts) or "—"


def _items(messages: Sequence[TicketMessage]) -> list[_Item]:
    items: list[_Item] = []
    files = 0
    for message in messages:
        file = None
        if message.attachment_file_id:
            files += 1
            icon = ATTACHMENT_LABEL.get(message.attachment_kind or "", DEFAULT_ATTACHMENT_LABEL).split(" ")[0]
            file = ScreenFile(files, int(message.id), icon)
        items.append(_Item(message, _line(message, file), file))
    return items


def _paginate(items: list[_Item]) -> list[list[_Item]]:
    """Pages of items, newest page first; each page keeps chat order."""
    pages: list[list[_Item]] = []
    current: list[_Item] = []
    size = 0
    for item in reversed(items):
        cost = len(item.line) + 80
        if current and size + cost > PAGE_CHARS:
            pages.append(current)
            current, size = [], 0
        current.insert(0, item)
        size += cost
    pages.append(current)
    return pages


def _same_group(previous: TicketMessage, message: TicketMessage) -> bool:
    if (previous.is_staff, previous.is_internal, previous.sender_id) != (
        message.is_staff, message.is_internal, message.sender_id
    ):
        return False
    before, after = _aware(previous.created_at), _aware(message.created_at)
    return before is not None and after is not None and after - before < GROUP_GAP


def _heading(message: TicketMessage, staff_names: dict[int, str]) -> str:
    if message.is_internal:
        who = f"📝 <b>یادداشت {html.escape(staff_names.get(int(message.sender_id), 'پشتیبانی'))}</b> <i>(مشتری نمی‌بیند)</i>"
    elif message.is_staff:
        who = f"🛡 <b>{html.escape(staff_names.get(int(message.sender_id), 'پشتیبانی'))}</b>"
    else:
        who = "👤 <b>مشتری</b>"
    created = _aware(message.created_at)
    return f"{who} · <i>{to_fa_digits(jalali_time(created))}</i>" if created else who


def _customer_heading(message: TicketMessage) -> str:
    who = "🛡 <b>پشتیبانی</b>" if message.is_staff else "👤 <b>شما</b>"
    created = _aware(message.created_at)
    return f"{who} · <i>{to_fa_digits(jalali_time(created))}</i>" if created else who


def _blocks(page: list[_Item], heading: Callable[[TicketMessage], str]) -> str:
    groups: list[list[_Item]] = []
    for item in page:
        if groups and _same_group(groups[-1][-1].message, item.message):
            groups[-1].append(item)
        else:
            groups.append([item])
    blocks = []
    for group in groups:
        body = "\n".join(item.line for item in group)
        tag = "blockquote expandable" if len(body) > FOLD_TEXT or body.count("\n") > 8 else "blockquote"
        blocks.append(f"{heading(group[0].message)}\n<{tag}>{body}</blockquote>")
    return "\n\n".join(blocks)


def status_line(ticket: Ticket, now: datetime) -> str:
    line = STATUS_LINE.get(ticket.status, html.escape(ticket.status or "—"))
    updated = _aware(ticket.updated_at)
    if ticket.status == TicketStatus.OPEN.value and updated is not None:
        waited = max(0, int((now - updated).total_seconds()))
        line += f" · {to_fa_digits(format_uptime(waited - waited % 60 if waited >= 60 else waited))}"
    return line


@dataclass(frozen=True, slots=True)
class ScreenContext:
    """What the header needs besides the ticket: who opened it, its category, staff display names."""

    opener: BotUser | None
    category: str | None
    staff_names: dict[int, str]


def render_staff_screen(
    ticket: Ticket, messages: Sequence[TicketMessage], context: ScreenContext, *, now: datetime, page: int = 0
) -> ConversationScreen:
    """The staff screen of ``ticket``; ``page`` 0 is the newest page."""
    head = [f"🎫 <b>تیکت #{int(ticket.id)}</b>" + (f" · {html.escape(context.category)}" if context.category else "")]
    head.append(f"👤 {html.escape(bot_user_ticket_who(context.opener, fallback_id=int(ticket.user_id)))}")
    head.append(f"📝 {html.escape(ticket.subject or '—')}")
    head.append(status_line(ticket, now))
    items = _items(messages)
    if not items:
        return ConversationScreen("\n".join(head + [RULE, "<i>پیامی ثبت نشده.</i>"]), 0, 1)
    pages = _paginate(items)
    page = max(0, min(int(page), len(pages) - 1))
    foot = []
    if len(pages) > 1:
        foot.append(f"📄 صفحهٔ {to_fa_digits(len(pages) - page)} از {to_fa_digits(len(pages))}")
    if ticket.status != TicketStatus.CLOSED.value:
        foot.append(COMPOSE_HINT)
    parts = head + [RULE, _blocks(pages[page], lambda m: _heading(m, context.staff_names))]
    if foot:
        parts += [RULE, *foot]
    files = [item.file for item in pages[page] if item.file]
    return ConversationScreen("\n".join(parts), page, len(pages), files)


def render_customer_screen(
    ticket: Ticket, messages: Sequence[TicketMessage], *, page: int = 0, can_write: bool = True
) -> ConversationScreen:
    """The customer's screen of their own ticket: staff notes never appear, staff are «پشتیبانی»."""
    head = [f"🎫 <b>تیکت #{int(ticket.id)}</b>", f"📝 {html.escape(ticket.subject or '—')}",
            CUSTOMER_STATUS_LINE.get(ticket.status, html.escape(ticket.status or "—"))]
    items = _items([m for m in messages if not m.is_internal])
    if not items:
        return ConversationScreen("\n".join(head + [RULE, "<i>پیامی ثبت نشده.</i>"]), 0, 1)
    pages = _paginate(items)
    page = max(0, min(int(page), len(pages) - 1))
    foot = []
    if len(pages) > 1:
        foot.append(f"📄 صفحهٔ {to_fa_digits(len(pages) - page)} از {to_fa_digits(len(pages))}")
    if can_write:
        foot.append(CUSTOMER_COMPOSE_HINT)
    parts = head + [RULE, _blocks(pages[page], _customer_heading)]
    if foot:
        parts += [RULE, *foot]
    files = [item.file for item in pages[page] if item.file]
    return ConversationScreen("\n".join(parts), page, len(pages), files)


async def staff_names(session: AsyncSession, messages: Sequence[TicketMessage]) -> dict[int, str]:
    """Display names of the staff who wrote in this ticket, by Telegram id, in one query."""
    ids = {int(m.sender_id) for m in messages if m.is_staff}
    if not ids:
        return {}
    rows = await session.execute(
        select(BotUser.telegram_id, BotUser.full_name, BotUser.username).where(BotUser.telegram_id.in_(ids))
    )
    return {int(tg): (name or (f"@{username}" if username else "پشتیبانی")) for tg, name, username in rows.all()}


async def waiting_ticket_ids(session: AsyncSession, shop_id: int | None) -> list[int]:
    """The desk's tickets waiting for staff, oldest first: the order staff walk with «قبلی / بعدی»."""
    rows = await session.scalars(
        select(Ticket.id)
        .where(Ticket.status == TicketStatus.OPEN.value, ticket_shop_clause(shop_id))
        .order_by(Ticket.id)
        .limit(QUEUE_LIMIT)
    )
    return [int(tid) for tid in rows.all()]


def neighbours(ids: list[int], ticket_id: int) -> tuple[int | None, int | None]:
    """The tickets before and after ``ticket_id`` in the queue; outside it, «next» is the first waiting one."""
    if ticket_id not in ids:
        return None, (ids[0] if ids else None)
    index = ids.index(ticket_id)
    return (ids[index - 1] if index > 0 else None), (ids[index + 1] if index + 1 < len(ids) else None)
