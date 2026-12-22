"""Tickets between a shop and the platform in the bots (web «تیکت‌ها», the panel part).

The platform owner sees every ticket, answers it and changes its status; a shop sees its own, opens new ones,
answers and closes them. Who acts comes from the bot the update arrived on and the service checks the ticket
against it on every tap.

Callback data: ``pnt:l:<page>`` list, ``pnt:v:<ticket>`` one ticket, ``pnt:r:<ticket>`` answer it,
``pnt:f:<ticket>:<message>`` its file, ``pnt:c:<ticket>`` ask before closing, ``pnt:s:<ticket>:<status>`` set status.
"""

from __future__ import annotations

import html
from collections.abc import Callable
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.feature_staff import resolve_feature_staff
from app.bot.form_wizard import BotContext, Choice, Step, Wizard, register_wizard, start_callback, start_wizard
from app.bot.handlers.queue_lists import PLATFORM_SCOPE, TICKETS, list_callback, shop_scope
from app.bot.nav_inline import with_inline_back
from app.bot.panel_ticket_entries import PANEL_TICKETS_CALLBACK, PANEL_TICKETS_ROOT
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, PanelTicket, PanelTicketMessage, PanelTicketStatus
from app.services import bot_feedback_texts as feedback
from app.services import panel_tickets as tickets
from app.services.date_display import format_date
from app.services.numbers import to_fa_digits
from app.services.shop_scope import is_platform_admin
from app.services.ticket_rules import SUBJECT_MAX, SUBJECT_TOO_LONG
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

router = Router(name="panel_tickets_bot")

PERMISSION = "tickets"
ID = r"\d{1,10}"
PAGE_SIZE = 8
MESSAGES_SHOWN = 6
MESSAGE_PREVIEW = 450
# Below Telegram's 4096 characters, with room for the heading's own tags.
TEXT_LIMIT = 3900
BODY_MAX = 3500
MISSING = "تیکت پیدا نشد"
CLOSED = PanelTicketStatus.CLOSED.value
OWNER_STATUSES = (
    (PanelTicketStatus.IN_PROGRESS.value, "⏳ در حال بررسی"),
    (PanelTicketStatus.OPEN.value, "🔓 باز کردن دوباره"),
)


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


async def _staff(callback: CallbackQuery, session: AsyncSession, context: BotContext) -> dict | None:
    """Who acts, or ``None`` after telling them they may not."""
    staff = await _authorize(session, context)
    if staff is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
    return staff


async def _authorize(session: AsyncSession, context: BotContext) -> dict | None:
    return await resolve_feature_staff(
        session, context.db_user, PERMISSION,
        is_reseller_bot=context.is_reseller_bot, reseller_owner_id=context.reseller_owner_id,
    )


async def _show(callback: CallbackQuery, session: AsyncSession, text: str, rows: list, back: str) -> None:
    if callback.message:
        markup = with_inline_back(InlineKeyboardMarkup(inline_keyboard=rows), await get_all_settings(session), back)
        await safe_edit_text(callback.message, text, reply_markup=markup)


# ---- list ----

def _is_unread(ticket: PanelTicket, *, is_owner: bool) -> bool:
    return bool(ticket.owner_unread if is_owner else ticket.answered_unread)


@router.callback_query(F.data.regexp(rf"^{PANEL_TICKETS_ROOT}:l:\d{{1,4}}$"))
async def show_list(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await _staff(callback, session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None:
        return
    await callback.answer()
    is_owner = is_platform_admin(staff)
    page = int(callback.data.split(":")[2])
    found, total = await tickets.tickets_page(session, staff, page=page, size=PAGE_SIZE)
    title = "🏢 تیکت‌های نمایندگان" if is_owner else "🏢 تیکت به مدیریت"
    lines = [f"<b>{title}: {to_fa_digits(total)}</b>", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for ticket in found:
        mark = "🔵 " if _is_unread(ticket, is_owner=is_owner) else ""
        who = f" — {html.escape(ticket.opener_label)}" if is_owner else ""
        status = tickets.STATUS_LABELS.get(ticket.status, ticket.status)
        lines.append(f"{mark}#{ticket.id} — {html.escape(ticket.subject[:60])}{who} — {status}")
        rows.append([_button(f"{mark}#{ticket.id} {ticket.subject}", f"{PANEL_TICKETS_ROOT}:v:{ticket.id}")])
    if not found:
        lines.append("تیکتی نیست.")
    pager = []
    if page > 0:
        pager.append(_button("◀️ قبلی", f"{PANEL_TICKETS_ROOT}:l:{page - 1}"))
    if (page + 1) * PAGE_SIZE < total:
        pager.append(_button("بعدی ▶️", f"{PANEL_TICKETS_ROOT}:l:{page + 1}"))
    rows += [pager] if pager else []
    if not is_owner:
        rows.append([_button("➕ تیکت جدید", start_callback(NEW_TICKET))])
    scope = PLATFORM_SCOPE if is_owner else shop_scope(int(staff["bot_user_id"]))
    await _show(callback, session, "\n".join(lines), rows, list_callback(scope, TICKETS))


# ---- one ticket ----

def _message_lines(message: PanelTicketMessage) -> str:
    body = (message.body or "").strip()
    shown = body[:MESSAGE_PREVIEW] + ("…" if len(body) > MESSAGE_PREVIEW else "")
    side = "🛠" if message.sender_role == "admin" else "🏪"
    when = format_date(message.created_at, with_time=True)
    return f"{side} <b>{html.escape(message.sender_label)}</b> — {when}\n{html.escape(shown)}"


def _ticket_text(ticket: PanelTicket, messages: list[PanelTicketMessage]) -> str:
    """The last messages, dropping the oldest while the whole text would not fit in one Telegram message."""
    head = (
        f"🏢 <b>تیکت #{ticket.id}: {html.escape(ticket.subject)}</b>\n"
        f"وضعیت: {tickets.STATUS_LABELS.get(ticket.status, ticket.status)} · "
        f"اولویت: {tickets.PRIORITY_LABELS.get(ticket.priority, ticket.priority)}\n"
        f"فرستنده: {html.escape(ticket.opener_label)}"
    )
    parts = [_message_lines(message) for message in messages[-MESSAGES_SHOWN:]]
    while len(parts) > 1 and len(head) + sum(len(part) + 2 for part in parts) > TEXT_LIMIT:
        parts.pop(0)
    hidden = len(messages) - len(parts)
    if hidden:
        parts.insert(0, f"<i>{to_fa_digits(hidden)} پیام قدیمی‌تر در وب‌پنل است.</i>")
    return "\n\n".join([head, *parts])


def _ticket_rows(ticket: PanelTicket, messages: list[PanelTicketMessage], *, is_owner: bool) -> list:
    root, ticket_id = PANEL_TICKETS_ROOT, int(ticket.id)
    rows = [
        [_button(f"📎 {message.attachment_name or 'پیوست'}", f"{root}:f:{ticket_id}:{message.id}")]
        for message in messages[-MESSAGES_SHOWN:] if message.attachment_path
    ]
    is_closed = ticket.status == CLOSED
    if not is_closed:
        rows.append([_button("💬 پاسخ", f"{root}:r:{ticket_id}"), _button("🗃 بستن", f"{root}:c:{ticket_id}")])
    if is_owner:
        # An open ticket can be taken up; a closed one can only be opened again.
        status, label = OWNER_STATUSES[1] if is_closed else OWNER_STATUSES[0]
        if ticket.status != status:
            rows.append([_button(label, f"{root}:s:{ticket_id}:{status}")])
    return rows


async def _render_ticket(callback: CallbackQuery, session: AsyncSession, staff: dict, ticket_id: int) -> None:
    ticket = await tickets.get_ticket(session, staff, ticket_id)
    if ticket is None:
        raise ValueError(MISSING)
    messages = sorted(ticket.messages, key=lambda message: message.id)
    text = _ticket_text(ticket, messages)
    rows = _ticket_rows(ticket, messages, is_owner=is_platform_admin(staff))
    await tickets.mark_viewed(session, staff, ticket)
    await _show(callback, session, text, rows, PANEL_TICKETS_CALLBACK)


@router.callback_query(F.data.regexp(
    rf"^{PANEL_TICKETS_ROOT}:(?:[vc]:{ID}|s:{ID}:(?:open|in_progress|closed))$"
))
async def ticket_action(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await _staff(callback, session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None:
        return
    _root, action, raw_id, *status = callback.data.split(":")
    ticket_id = int(raw_id)
    try:
        if action == "s":
            await tickets.set_status(session, staff, ticket_id, status=status[0])
        if action == "c":
            await _ask_close(callback, session, staff, ticket_id)
        else:
            await _render_ticket(callback, session, staff, ticket_id)
    except (PermissionError, ValueError) as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(feedback.SAVED if action == "s" else None)


async def _ask_close(callback: CallbackQuery, session: AsyncSession, staff: dict, ticket_id: int) -> None:
    ticket = await tickets.get_ticket(session, staff, ticket_id, load_messages=False)
    if ticket is None:
        raise ValueError(MISSING)
    text = f"⚠️ تیکت <b>#{ticket.id}: {html.escape(ticket.subject)}</b> بسته شود؟ بعد از آن پاسخی به آن نمی‌رسد."
    rows = [[_button("🗃 بله، ببند", f"{PANEL_TICKETS_ROOT}:s:{ticket_id}:{CLOSED}")]]
    await _show(callback, session, text, rows, f"{PANEL_TICKETS_ROOT}:v:{ticket_id}")


@router.callback_query(F.data.regexp(rf"^{PANEL_TICKETS_ROOT}:f:{ID}:{ID}$"))
async def send_attachment(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await _staff(callback, session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None:
        return
    ticket_id, message_id = (int(part) for part in callback.data.split(":")[2:])
    ticket = await tickets.get_ticket(session, staff, ticket_id)
    message = next((row for row in ticket.messages if row.id == message_id), None) if ticket else None
    path = tickets.resolve_ticket_attachment_path(message.attachment_path) if message else None
    if path is None:
        await callback.answer("فایل پیدا نشد", show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await callback.message.answer_document(FSInputFile(path, filename=message.attachment_name or path.name))


# ---- new ticket and answer ----

def _text(label: str, low: int, high: int, too_long: str) -> Callable[[str], str]:
    def parse(raw: str) -> str:
        value = raw.strip()
        if len(value) < low:
            raise ValueError(f"{label} حداقل {to_fa_digits(low)} نویسه باشد")
        if len(value) > high:
            raise ValueError(too_long)
        return value

    return parse


_BODY = _text("متن پیام", 1, BODY_MAX, f"متن پیام حداکثر {to_fa_digits(BODY_MAX)} نویسه باشد")


async def _submit_new(session: AsyncSession, staff: dict, values: dict[str, Any]) -> str:
    try:
        ticket = await tickets.create_ticket(
            session, staff, subject=values["subject"], body=values["body"], priority=values["priority"]
        )
    except PermissionError as exc:
        raise ValueError(str(exc)) from exc
    return f"تیکت #{to_fa_digits(ticket.id)} برای مدیریت ثبت شد."


async def _submit_reply(session: AsyncSession, staff: dict, values: dict[str, Any]) -> str:
    try:
        ticket = await tickets.reply_ticket(session, staff, int(values["ticket_id"]), body=values["body"])
    except PermissionError as exc:
        raise ValueError(str(exc)) from exc
    return f"پاسخ تیکت #{to_fa_digits(ticket.id)} ثبت شد."


def _back_to_list(_staff: dict) -> str:
    return PANEL_TICKETS_CALLBACK


NEW_TICKET = register_wizard(Wizard(
    key="pntnew", title="تیکت جدید به مدیریت", authorize=_authorize, submit=_submit_new, back=_back_to_list,
    steps=(
        Step("subject", "موضوع", "موضوع تیکت را کوتاه بنویسید:", parse=_text("موضوع", 3, SUBJECT_MAX, SUBJECT_TOO_LONG)),
        Step("priority", "اولویت", "اولویت تیکت را انتخاب کنید:",
             choices=tuple(Choice(value, label) for value, label in tickets.PRIORITY_LABELS.items())),
        Step("body", "متن", "متن پیام را بفرستید:", parse=_BODY),
    ),
))
REPLY = register_wizard(Wizard(
    key="pntrep", title="پاسخ به تیکت", authorize=_authorize, submit=_submit_reply, back=_back_to_list,
    steps=(Step("body", "پاسخ", "متن پاسخ را بفرستید:", parse=_BODY),),
))


@router.callback_query(F.data.regexp(rf"^{PANEL_TICKETS_ROOT}:r:{ID}$"))
async def start_reply(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await _staff(callback, session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None:
        return
    ticket_id = int(callback.data.split(":")[2])
    ticket = await tickets.get_ticket(session, staff, ticket_id, load_messages=False)
    if ticket is None or ticket.status == CLOSED:
        await callback.answer(MISSING if ticket is None else "تیکت بسته است", show_alert=True)
        return
    await callback.answer()
    await start_wizard(callback, state, session, wizard=REPLY, actor=staff, initial={"ticket_id": ticket_id})
