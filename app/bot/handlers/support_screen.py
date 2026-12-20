"""The customer's ticket as one conversation screen, like the staff screen but from the customer's side.

Opening a ticket turns the pressed message into the screen; while it is open, whatever the customer
sends (text, photo or file, under the desk's rules) is added to that ticket and the screen moves
down to show it. A staff answer arrives inside the open screen (``ticket_live_screens``). The screen
stops taking messages after ``IDLE_SECONDS`` without activity, so a later message is not filed under
an old ticket by accident.
"""

from __future__ import annotations

import html
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.album_batch import join_album, leave_album, settle_album
from app.bot.chat_cleanup import panel_from_edit
from app.bot.handlers.support import message_attachment
from app.bot.ticket_file_view import drop_file_view, is_file_view, send_ticket_file
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Ticket, TicketMessage, TicketStatus
from app.services import bot_feedback_texts as feedback
from app.services.customer_support import (
    SupportActor,
    SupportError,
    body_with_attachment,
    can_reopen,
    mark_answers_seen,
    notify_staff,
    reply_customer_ticket,
)
from app.services.numbers import to_fa_digits
from app.services.ticket_buttons import close_button
from app.services.ticket_conversation import ConversationScreen, render_customer_screen
from app.services.ticket_live_screens import CUSTOMER, set_renderer, unwatch, watch, watching
from app.services.ticket_rules import TicketRules, ticket_rules
from app.services.tickets import get_ticket
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

router = Router(name="support_screen")

PREFIX = "sts"
IDLE_SECONDS = 15 * 60
IDLE_TEXT = "صفحهٔ تیکت #{tid} مدتی باز مانده بود؛ این پیام ثبت نشد. برای ادامه دوباره بازش کنید."
UNSUPPORTED_TEXT = "فقط متن، عکس یا فایل به تیکت اضافه می‌شود."
ALBUM_NOTE = "📎 {count} فایل در یک آلبوم"
CLOSED_TEXT = "این تیکت بسته است؛ پیام ثبت نشد."
FILE_BUTTONS = 8
FILES_PER_ROW = 4
FILE_GONE_TEXT = "فایل در دسترس نیست"
# ticket_messages.id is a 32-bit integer; a larger id in a forged button would fail in the database.
MAX_MESSAGE_ID = 2**31 - 1


class CustomerTicketStates(StatesGroup):
    focus = State()


def screen_callback(ticket_id: int, page: int = 0) -> str:
    return f"{PREFIX}:o:{int(ticket_id)}:{int(page)}"


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def file_callback(message_id: int) -> str:
    return f"{PREFIX}:f:{int(message_id)}"


def _file_rows(screen: ConversationScreen) -> list[list[InlineKeyboardButton]]:
    """One button per file on this page, so a photo the customer sent can be opened after it left the chat."""
    buttons = [_button(f"{f.icon} {to_fa_digits(f.number)}", file_callback(f.message_id))
               for f in screen.files[-FILE_BUTTONS:]]
    return [buttons[i:i + FILES_PER_ROW] for i in range(0, len(buttons), FILES_PER_ROW)]


async def customer_ticket(session: AsyncSession, db_user: BotUser, ticket_id: int, *,
                          reseller_owner_id: int | None) -> Ticket | None:
    """The ticket when it is this customer's own and belongs to this bot's desk."""
    ticket = await get_ticket(session, int(ticket_id))
    desk = int(reseller_owner_id) if reseller_owner_id else None
    if ticket is None or int(ticket.user_id) != int(db_user.id):
        return None
    return ticket if (int(ticket.reseller_id) if ticket.reseller_id else None) == desk else None


def _can_write(ticket: Ticket, rules: TicketRules) -> bool:
    if ticket.status != TicketStatus.CLOSED.value:
        return True
    return can_reopen(ticket, rules, datetime.now(timezone.utc))


async def build_customer_screen(
    session: AsyncSession, ticket: Ticket, page: int
) -> tuple[ConversationScreen, InlineKeyboardMarkup, bool]:
    """The screen, its buttons, and whether the customer may still write to the ticket."""
    ui = await get_all_settings(session)
    can_write = _can_write(ticket, ticket_rules(ui))
    messages = sorted(ticket.messages or [], key=lambda m: int(m.id))
    screen = render_customer_screen(ticket, messages, page=page, can_write=can_write)
    rows = _file_rows(screen)
    tid = int(ticket.id)
    paging = []
    if screen.page + 1 < screen.pages:
        paging.append(_button("⬅️ قدیمی‌تر", screen_callback(tid, screen.page + 1)))
    if screen.page > 0:
        paging.append(_button("تازه‌تر ➡️", screen_callback(tid, screen.page - 1)))
    if paging:
        rows.append(paging)
    bottom = [close_button("🗃 بستن تیکت", f"tkt:close:{tid}")] if ticket.status != TicketStatus.CLOSED.value else []
    bottom.append(kb.back_button(ui, "support:list"))
    rows.append(bottom)
    return screen, InlineKeyboardMarkup(inline_keyboard=rows), can_write


async def _render_live(session: AsyncSession, ticket_id: int, viewer_tg: int) -> tuple[str, InlineKeyboardMarkup] | None:
    """The newest page of the customer's open screen, for a staff answer arriving while it is open."""
    _ = viewer_tg  # the customer's screen looks the same to whoever owns the ticket
    ticket = await get_ticket(session, ticket_id)
    if ticket is None:
        return None
    screen, markup, _can = await build_customer_screen(session, ticket, 0)
    return screen.text, markup


set_renderer(_render_live, kind=CUSTOMER)


async def leave_customer_screen(state: FSMContext) -> None:
    unwatch(bot_id=state.key.bot_id, chat_id=state.key.chat_id)
    await state.clear()


async def _remember(state: FSMContext, ticket: Ticket, screen_id: int, page: int, *, can_write: bool) -> None:
    """Keep the screen open for typing when the customer may write, and only on its newest page."""
    if not can_write or page != 0:
        await leave_customer_screen(state)
        return
    key = state.key
    watch(bot_id=key.bot_id, chat_id=key.chat_id, ticket_id=int(ticket.id), message_id=int(screen_id),
          viewer_tg=key.user_id, kind=CUSTOMER)
    await state.set_state(CustomerTicketStates.focus)
    await state.set_data({"ticket_id": int(ticket.id), "at": time.time()})


async def show_customer_screen(callback: CallbackQuery, session: AsyncSession, state: FSMContext,
                               ticket: Ticket, page: int = 0) -> None:
    """Turn the pressed message into the ticket's screen (a message that cannot be edited gets one below)."""
    message = callback.message
    if not isinstance(message, Message):
        return
    screen, markup, can_write = await build_customer_screen(session, ticket, page)
    screen_id = int(message.message_id)
    if is_file_view(message):
        # «بازگشت» under an opened file: the screen comes back below and the file leaves.
        screen_id = int((await message.answer(screen.text, reply_markup=markup)).message_id)
        await drop_file_view(message)
    elif await safe_edit_text(message, screen.text, reply_markup=markup):
        # The notice that opened it is the ticket's screen now; it leaves with the screen.
        panel_from_edit(message)
    else:
        screen_id = int((await message.answer(screen.text, reply_markup=markup)).message_id)
    await _remember(state, ticket, screen_id, screen.page, can_write=can_write)
    if screen.page == 0:
        # The newest page shows the latest answer, so it is read (the Mini App badge drops too).
        await mark_answers_seen(session, int(ticket.id))


@router.callback_query(F.data.regexp(rf"^{PREFIX}:o:\d{{1,12}}:\d{{1,4}}$"))
async def open_customer_screen(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    reseller_owner_id: int | None = None,
) -> None:
    _prefix, _action, ticket_id, page = (callback.data or "").split(":")
    ticket = await customer_ticket(session, db_user, int(ticket_id), reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await show_customer_screen(callback, session, state, ticket, int(page))


async def _delete(message: Message, message_id: int) -> None:
    try:
        await message.bot.delete_message(chat_id=int(message.chat.id), message_id=int(message_id))
    except TelegramAPIError:
        logger.debug("customer ticket screen message already gone", exc_info=True)


@dataclass(frozen=True, slots=True)
class SavedInput:
    """A customer message saved to the ticket, with what staff are told about it."""

    ticket: Ticket
    actor: SupportActor
    staff_body: str


async def _save_message(message: Message, session: AsyncSession, db_user: BotUser, ticket: Ticket, *,
                        shop_id: int | None) -> SavedInput:
    """Save what the customer sent to the ticket; raises ``SupportError``."""
    attachment = message_attachment(message)
    actor = SupportActor.of(db_user, shop_id=shop_id)
    body = message.caption if attachment else message.text
    rules = ticket_rules(await get_all_settings(session))
    saved = await reply_customer_ticket(session, actor, int(ticket.id), body=body, rules=rules, attachment=attachment)
    return SavedInput(saved, actor, body_with_attachment(body, attachment, rules))


def album_staff_body(body: str, photos: int) -> str:
    """The staff alert of an album names how many files came with it."""
    return body if photos <= 1 else f"{body}\n{ALBUM_NOTE.format(count=to_fa_digits(photos))}"


@router.message(CustomerTicketStates.focus)
async def customer_screen_input(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    reseller_owner_id: int | None = None,
) -> None:
    data = await state.get_data()
    if kb.is_cancel_text(message.text):
        await leave_customer_screen(state)
        await message.answer(feedback.CANCELLED)
        return
    ticket = await customer_ticket(session, db_user, int(data.get("ticket_id") or 0),
                                   reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await leave_customer_screen(state)
        await message.answer(feedback.NOT_FOUND)
        return
    open_screen = watching(int(message.bot.id), int(message.chat.id), int(ticket.id), kind=CUSTOMER)
    if open_screen is None or time.time() - float(data.get("at") or 0) > IDLE_SECONDS:
        await leave_customer_screen(state)
        markup = InlineKeyboardMarkup(inline_keyboard=[[_button("💬 باز کردن", screen_callback(int(ticket.id)))]])
        await message.answer(IDLE_TEXT.format(tid=int(ticket.id)), reply_markup=markup)
        return
    if not (message.text or message.photo or message.document):
        await message.answer(UNSUPPORTED_TEXT)
        return
    album = (int(message.bot.id), int(message.chat.id), message.media_group_id) if message.media_group_id else None
    leads = album is None or join_album(album)
    try:
        saved = await _save_message(message, session, db_user, ticket, shop_id=reseller_owner_id)
    except SupportError as exc:
        if album is not None and leads:
            leave_album(album)
        await message.answer(html.escape(str(exc)))
        return
    # Saved: the screen below shows it, and a file stays reachable from its numbered button.
    await _delete(message, int(message.message_id))
    if not leads:
        # The album's first photo refreshes the screen and alerts staff once for the whole album.
        return
    photos = await settle_album(album) if album else 1
    await notify_staff(message.bot, session, saved.actor, saved.ticket, body=album_staff_body(saved.staff_body, photos))
    await _delete(message, open_screen.message_id)
    refreshed = await get_ticket(session, int(saved.ticket.id)) or saved.ticket
    screen, markup, can_write = await build_customer_screen(session, refreshed, 0)
    sent = await message.answer(screen.text, reply_markup=markup)
    await _remember(state, refreshed, int(sent.message_id), 0, can_write=can_write)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:f:\d{{1,10}}$"))
async def send_customer_file(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, reseller_owner_id: int | None = None,
) -> None:
    """Send a file of the customer's own ticket back to them; staff notes are never reachable."""
    message_id = int((callback.data or "").rsplit(":", 1)[-1])
    held = await session.get(TicketMessage, message_id) if 1 <= message_id <= MAX_MESSAGE_ID else None
    ticket = None
    if held is not None and held.attachment_file_id and not held.is_internal:
        ticket = await customer_ticket(session, db_user, int(held.ticket_id), reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    try:
        await send_ticket_file(
            callback.bot, callback.from_user.id, ticket_id=int(ticket.id), kind=held.attachment_kind,
            file_id=held.attachment_file_id, back_data=screen_callback(int(ticket.id)),
        )
    except TelegramAPIError:
        logger.warning("customer ticket file could not be sent message=%s", held.id, exc_info=True)
        await callback.answer(FILE_GONE_TEXT, show_alert=True)
        return
    await callback.answer()
