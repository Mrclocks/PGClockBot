"""Staff side of a ticket: one conversation screen, edited in place.

The screen shows the header and the conversation (see ``ticket_conversation``) with the files,
canned replies and actions as buttons. While it is open, whatever the staff member sends goes to
the customer; a message starting with «!» is an internal note. Their typed message is removed and
the screen is drawn again at the bottom, so the chat holds this one screen. Sending switches itself
off after ``IDLE_SECONDS`` without activity, so nothing reaches a customer by accident. A Telegram
reply to a ticket's staff notice answers that ticket at once.
"""

from __future__ import annotations

import html
import logging
import time
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.chat_cleanup import panel_from_edit
from app.bot.handlers.support import message_attachment
from app.bot.ticket_access import STAFF, ticket_actor_role
from app.bot.ticket_file_view import drop_file_view, is_file_view
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Ticket, TicketMessage, TicketStatus
from app.services import bot_feedback_texts as feedback
from app.services.notice_links import notice_markup
from app.services.notifications import customer_markup
from app.services.numbers import to_fa_digits
from app.services.ticket_answer_message import StaffAnswer
from app.services.ticket_buttons import answer_button, close_button, two_columns
from app.services.ticket_answers import (
    answer_ticket,
    close_answered,
    is_note,
    note_ticket,
    take_back_answer,
    undoable_answer,
)
from app.services.ticket_canned import list_canned
from app.services.ticket_closing import close_as_duplicate, close_rejected
from app.services.ticket_categories import category_titles
from app.services.ticket_conversation import (
    ConversationScreen,
    ScreenContext,
    neighbours,
    render_staff_screen,
    staff_names,
    waiting_ticket_ids,
)
from app.services.ticket_live_screens import set_renderer, unwatch, watch
from app.services.ticket_notices import adopt_notice, ticket_of_notice, withdraw_customer_notice
from app.services.tickets import get_ticket

logger = logging.getLogger(__name__)
router = Router(name="ticket_screen")

PREFIX = "tkv"
IDLE_SECONDS = 15 * 60
FILE_BUTTONS = 8
FILES_PER_ROW = 4
IDLE_TEXT = (
    "⏱ ارسال نشد: صفحهٔ تیکت #{tid} بیش از ۱۵ دقیقه بی‌استفاده باز بود.\n"
    "برای ارسال، تیکت را دوباره باز کنید و پیام را بفرستید."
)
TEXT_ONLY_TEXT = "⚠️ این‌جا متن بفرستید."
MODE_ANSWER = "answer"
MODE_CLOSE = "close"
MODE_DUPLICATE = "duplicate"
MODE_REJECT = "reject"
TAKEN_BACK_TEXT = "🗑 پاسخ از چت مشتری پاک شد."
UNSUPPORTED_TEXT = "⚠️ فقط متن، عکس یا فایل برای مشتری فرستاده می‌شود."


def staff_answer(message: Message) -> StaffAnswer:
    """The staff member's message as an answer: its text, its formatting when it has any, and its file."""
    text = message.text if message.text is not None else (message.caption or "")
    formatted = bool(message.entities or message.caption_entities)
    return StaffAnswer(text, message.html_text if formatted else None, message_attachment(message))


class TicketScreenStates(StatesGroup):
    focus = State()


def screen_callback(ticket_id: int, page: int = 0) -> str:
    return f"{PREFIX}:o:{int(ticket_id)}:{int(page)}"


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


async def staff_ticket(
    session: AsyncSession, db_user: BotUser, ticket_id: int, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Ticket | None:
    """The ticket when the caller is its shop's staff (checked on every action, never trusted from state)."""
    ticket = await get_ticket(session, int(ticket_id))
    if ticket is None:
        return None
    role = await ticket_actor_role(
        session, db_user, ticket, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return ticket if role == STAFF else None


async def build_screen(
    session: AsyncSession, ticket: Ticket, page: int, *, viewer_tg: int
) -> tuple[ConversationScreen, InlineKeyboardMarkup]:
    messages = sorted(ticket.messages or [], key=lambda m: int(m.id))
    opener = await session.get(BotUser, int(ticket.user_id)) if ticket.user_id else None
    titles = await category_titles(session, {int(ticket.category_id)}) if ticket.category_id else {}
    context = ScreenContext(opener, titles.get(int(ticket.category_id or 0)), await staff_names(session, messages))
    now = datetime.now(timezone.utc)
    screen = render_staff_screen(ticket, messages, context, now=now, page=page)
    undoable = undoable_answer(messages, viewer_tg, now) if ticket.status != TicketStatus.CLOSED.value else None
    return screen, await _screen_markup(session, ticket, screen, undoable_id=int(undoable.id) if undoable else None)


async def _render_live(session: AsyncSession, ticket_id: int, viewer_tg: int) -> tuple[str, InlineKeyboardMarkup] | None:
    """The newest page of an open ticket's screen, for redrawing it when the customer writes."""
    ticket = await get_ticket(session, ticket_id)
    if ticket is None or ticket.status == TicketStatus.CLOSED.value:
        return None
    screen, markup = await build_screen(session, ticket, 0, viewer_tg=viewer_tg)
    return screen.text, markup


set_renderer(_render_live)


def _file_rows(screen: ConversationScreen) -> list[list[InlineKeyboardButton]]:
    buttons = [button(f"{f.icon} {to_fa_digits(f.number)}", f"tkt:att:{f.message_id}") for f in screen.files[-FILE_BUTTONS:]]
    return [buttons[i:i + FILES_PER_ROW] for i in range(0, len(buttons), FILES_PER_ROW)]


def _page_row(ticket_id: int, screen: ConversationScreen) -> list[InlineKeyboardButton]:
    row = []
    if screen.page < screen.pages - 1:
        row.append(button("⬆️ قدیمی‌تر", screen_callback(ticket_id, screen.page + 1)))
    if screen.page > 0:
        row.append(button("⬇️ جدیدتر", screen_callback(ticket_id, screen.page - 1)))
    return row


async def _screen_markup(
    session: AsyncSession, ticket: Ticket, screen: ConversationScreen, *, undoable_id: int | None
) -> InlineKeyboardMarkup:
    tid = int(ticket.id)
    rows = _file_rows(screen)
    paging = _page_row(tid, screen)
    if paging:
        rows.append(paging)
    actions: list[InlineKeyboardButton] = []
    if ticket.status != TicketStatus.CLOSED.value:
        if await list_canned(session, ticket.reseller_id):
            actions.append(answer_button("⚡️ پاسخ آماده", f"{PREFIX}:q:{tid}"))
        actions.append(close_button("✅ بستن", f"{PREFIX}:cl:{tid}"))
    if undoable_id is not None:
        actions.append(button("🗑 پس گرفتن پاسخ آخر", f"{PREFIX}:u:{undoable_id}"))
    # The customer card opens under the screen, so the screen (and its live updates) stays put.
    customer = notice_markup(customer_markup(user_id=int(ticket.user_id), service_id=None, shop_id=ticket.reseller_id))
    actions.extend(b for row in (customer.inline_keyboard if customer else []) for b in row)
    rows.extend(two_columns(actions))
    previous, following = neighbours(await waiting_ticket_ids(session, ticket.reseller_id), tid)
    nav = [button("◀️ قبلی", screen_callback(previous))] if previous else []
    if following:
        nav.append(button("بعدی ▶️", screen_callback(following)))
    nav.append(button("🔙 تیکت‌ها", f"{PREFIX}:ls:{tid}"))
    rows.extend(two_columns(nav))
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def leave_screen(state: FSMContext) -> None:
    """Forget the open screen: no more typed answers to it and no more live redraws."""
    unwatch(bot_id=state.key.bot_id, chat_id=state.key.chat_id)
    await state.clear()


async def remember_screen(
    state: FSMContext, ticket: Ticket, screen_id: int | None, page: int, *, mode: str = MODE_ANSWER
) -> None:
    """While the screen is open, the staff member's next message does what ``mode`` says.

    An open screen in answer mode is also redrawn in place when the customer writes.
    """
    key = state.key
    if ticket.status == TicketStatus.CLOSED.value or screen_id is None:
        await leave_screen(state)
        return
    if mode == MODE_ANSWER:
        watch(bot_id=key.bot_id, chat_id=key.chat_id, ticket_id=int(ticket.id), message_id=int(screen_id),
              viewer_tg=key.user_id)
    else:
        unwatch(bot_id=key.bot_id, chat_id=key.chat_id)
    await state.set_state(TicketScreenStates.focus)
    await state.set_data(
        {"ticket_id": int(ticket.id), "screen_id": int(screen_id), "page": int(page), "at": time.time(), "mode": mode}
    )


async def show_screen_in_place(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, ticket: Ticket, page: int = 0
) -> None:
    """Turn the pressed message into the ticket's screen; a staff notice stops being a notice then."""
    message = callback.message
    if not isinstance(message, Message):
        return
    await adopt_notice(session, bot_id=int(callback.bot.id), chat_id=int(message.chat.id), message_id=int(message.message_id))
    screen, markup = await build_screen(session, ticket, page, viewer_tg=int(callback.from_user.id))
    screen_id: int | None = int(message.message_id)
    if is_file_view(message):
        # «بازگشت» under an opened file: the screen comes back below and the file leaves.
        screen_id = int((await message.answer(screen.text, reply_markup=markup)).message_id)
        await drop_file_view(message)
    elif await safe_edit_text(message, screen.text, reply_markup=markup):
        panel_from_edit(message)
    else:
        sent = await message.answer(screen.text, reply_markup=markup)
        screen_id = int(sent.message_id)
    await remember_screen(state, ticket, screen_id, screen.page)


async def _redraw_at_bottom(message: Message, session: AsyncSession, state: FSMContext, ticket: Ticket) -> None:
    """Send the screen again under the chat and remove the previous one."""
    old_id = (await state.get_data()).get("screen_id")
    screen, markup = await build_screen(session, ticket, 0, viewer_tg=int(message.from_user.id))
    sent = await message.answer(screen.text, reply_markup=markup)
    if old_id and int(old_id) != int(sent.message_id):
        await _delete(message.bot, int(message.chat.id), int(old_id))
    await remember_screen(state, ticket, int(sent.message_id), screen.page)


async def _delete(bot: Bot, chat_id: int, message_id: int) -> None:
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except TelegramAPIError:
        logger.debug("ticket screen message already gone chat=%s", chat_id, exc_info=True)


def callback_ids(data: str | None) -> list[int]:
    return [int(part) for part in (data or "").split(":")[2:]]


@router.callback_query(F.data.regexp(rf"^{PREFIX}:o:\d{{1,12}}:\d{{1,3}}$"))
async def open_screen(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    ticket_id, page = callback_ids(callback.data)
    ticket = await staff_ticket(session, db_user, ticket_id, is_reseller_bot=is_reseller_bot,
                                 reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    await show_screen_in_place(callback, session, state, ticket, page)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:u:\d{{1,12}}$"))
async def take_back(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """Take a fresh answer back: out of the ticket, then out of the customer's chat."""
    (message_id,) = callback_ids(callback.data)
    row = await session.get(TicketMessage, message_id)
    ticket = await staff_ticket(session, db_user, int(row.ticket_id), is_reseller_bot=is_reseller_bot,
                                 reseller_owner_id=reseller_owner_id) if row else None
    if ticket is None:
        await callback.answer(feedback.NO_ACCESS if row else feedback.NOT_FOUND, show_alert=True)
        return
    try:
        taken = await take_back_answer(session, message_id, sender_tg=int(db_user.telegram_id),
                                       now=datetime.now(timezone.utc))
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    customer = await session.get(BotUser, int(ticket.user_id))
    if customer is not None and customer.telegram_id:
        await withdraw_customer_notice(callback.bot, session, chat_id=int(customer.telegram_id),
                                       message_id=taken.customer_message_id, ticket_id=taken.ticket_id)
    await callback.answer(TAKEN_BACK_TEXT)
    await show_screen_in_place(callback, session, state, await get_ticket(session, taken.ticket_id) or ticket)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:q:\d{{1,12}}$"))
async def canned_menu(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """The desk's canned replies; one opens its preview, from which it is sent."""
    (ticket_id,) = callback_ids(callback.data)
    ticket = await staff_ticket(session, db_user, ticket_id, is_reseller_bot=is_reseller_bot,
                                 reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    await leave_screen(state)
    replies = await list_canned(session, ticket.reseller_id)
    rows = two_columns([button(f"📋 {reply.title}"[:40], f"tkt:cr:{ticket_id}:{int(reply.id)}") for reply in replies])
    rows.append([kb.back_button(None, screen_callback(ticket_id))])
    text = f"⚡️ <b>پاسخ آماده برای تیکت #{ticket_id}</b>\nیکی را انتخاب کنید؛ پیش از ارسال نشانتان داده می‌شود."
    await safe_edit_text(callback.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.regexp(rf"^{PREFIX}:ls:\d{{1,12}}$"))
async def back_to_list(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    (ticket_id,) = callback_ids(callback.data)
    ticket = await staff_ticket(session, db_user, ticket_id, is_reseller_bot=is_reseller_bot,
                                 reseller_owner_id=reseller_owner_id)
    await leave_screen(state)
    await callback.answer()
    if ticket is None or not isinstance(callback.message, Message):
        return
    if ticket.reseller_id:
        # Breaks the import cycle reseller -> ticket handlers -> reseller.
        from app.bot.handlers.reseller import present_reseller_tickets_list

        await present_reseller_tickets_list(callback.message, session, db_user, is_reseller_bot=is_reseller_bot,
                                            reseller_owner_id=reseller_owner_id, edit=True)
        return
    # Breaks the import cycle admin -> ticket handlers -> admin.
    from app.bot.handlers.admin import _present_admin_tickets_list

    await _present_admin_tickets_list(callback.message, session, edit=True)


async def _answer(message: Message, session: AsyncSession, ticket: Ticket, sender: int, actor: str | None) -> None:
    if is_note(message.text):
        await note_ticket(session, ticket, message.text, sender_tg=sender)
    else:
        await answer_ticket(message.bot, session, ticket, staff_answer(message), sender_tg=sender, actor_name=actor)


async def _close(message: Message, session: AsyncSession, ticket: Ticket, sender: int, actor: str | None) -> None:
    await close_answered(message.bot, session, ticket, staff_answer(message), sender_tg=sender, actor_name=actor)


async def _duplicate(message: Message, session: AsyncSession, ticket: Ticket, sender: int, actor: str | None) -> None:
    await close_as_duplicate(message.bot, session, ticket, message.text, sender_tg=sender, actor_name=actor)


async def _reject(message: Message, session: AsyncSession, ticket: Ticket, sender: int, actor: str | None) -> None:
    await close_rejected(message.bot, session, ticket, message.text, sender_tg=sender, actor_name=actor)


# What the next message does, by the screen's mode; a typed number or reason must be text.
MODE_ACTIONS = {MODE_ANSWER: _answer, MODE_CLOSE: _close, MODE_DUPLICATE: _duplicate, MODE_REJECT: _reject}
TEXT_ONLY_MODES = frozenset({MODE_DUPLICATE, MODE_REJECT})


async def _send_from_screen(message: Message, session: AsyncSession, db_user: BotUser, ticket: Ticket, *,
                            mode: str) -> None:
    """Deliver what the staff member typed, the way the screen's mode says."""
    if mode in TEXT_ONLY_MODES and not message.text:
        raise ValueError(TEXT_ONLY_TEXT)
    action = MODE_ACTIONS.get(mode, _answer)
    await action(message, session, ticket, int(db_user.telegram_id), db_user.full_name or db_user.username)


@router.message(TicketScreenStates.focus)
async def screen_input(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    data = await state.get_data()
    if kb.is_cancel_text(message.text):
        await leave_screen(state)
        await message.answer(feedback.CANCELLED)
        return
    ticket = await staff_ticket(session, db_user, int(data.get("ticket_id") or 0), is_reseller_bot=is_reseller_bot,
                                 reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await leave_screen(state)
        await message.answer(feedback.NO_ACCESS)
        return
    if time.time() - float(data.get("at") or 0) > IDLE_SECONDS:
        await leave_screen(state)
        markup = InlineKeyboardMarkup(inline_keyboard=[[button("💬 باز کردن", screen_callback(ticket.id))]])
        await message.answer(IDLE_TEXT.format(tid=int(ticket.id)), reply_markup=markup)
        return
    if not (message.text or message.photo or message.document):
        await message.answer(UNSUPPORTED_TEXT)
        return
    await _deliver_and_redraw(message, session, db_user, state, ticket, mode=str(data.get("mode") or MODE_ANSWER))


async def _deliver_and_redraw(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
                              ticket: Ticket, *, mode: str) -> None:
    try:
        await _send_from_screen(message, session, db_user, ticket, mode=mode)
    except ValueError as exc:
        await message.answer(html.escape(str(exc)))
        return
    await _delete(message.bot, int(message.chat.id), int(message.message_id))
    refreshed = await get_ticket(session, int(ticket.id))
    await _redraw_at_bottom(message, session, state, refreshed or ticket)


class RepliesToTicketNotice(Filter):
    """A Telegram reply to one of this chat's ticket notices: ``{"notice_ticket_id": id}``."""

    async def __call__(self, message: Message, session: AsyncSession) -> bool | dict[str, int]:
        replied = message.reply_to_message
        if replied is None or not (message.text or message.photo or message.document):
            return False
        ticket_id = await ticket_of_notice(
            session, bot_id=int(message.bot.id), chat_id=int(message.chat.id), message_id=int(replied.message_id)
        )
        return {"notice_ticket_id": ticket_id} if ticket_id else False


@router.message(RepliesToTicketNotice())
async def reply_to_notice(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, notice_ticket_id: int,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """Answering a notice with a Telegram reply sends at once, then opens the ticket's screen."""
    ticket = await staff_ticket(session, db_user, notice_ticket_id, is_reseller_bot=is_reseller_bot,
                                 reseller_owner_id=reseller_owner_id)
    if ticket is None:
        await message.answer(feedback.NO_ACCESS)
        return
    await leave_screen(state)
    await _deliver_and_redraw(message, session, db_user, state, ticket, mode=MODE_ANSWER)
