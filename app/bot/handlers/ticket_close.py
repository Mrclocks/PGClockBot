"""Closing a ticket from its conversation screen: now, after a last message, as a duplicate, or refused.

The menu only sets what the staff member's next message does on the screen (see
``ticket_screen.MODE_ACTIONS``); the number or the reason is typed like any answer.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.ticket_screen import (
    MODE_CLOSE,
    MODE_DUPLICATE,
    MODE_REJECT,
    PREFIX,
    button,
    callback_ids,
    leave_screen,
    TicketScreenStates,
    remember_screen,
    screen_callback,
    show_screen_in_place,
    staff_ticket,
)
from app.bot.nav_input import QuickAnswer, quick_answer_rows, remember_quick_answers
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Ticket, TicketStatus
from app.services import bot_feedback_texts as feedback
from app.services.ticket_buttons import close_button
from app.services.ticket_closing import DEFAULT_MARK
from app.services.tickets import close_ticket

router = Router(name="ticket_close")

CLOSE_TEXT = (
    "✅ <b>بستن تیکت #{tid}</b> — چطور بسته شود؟\n\n"
    "✅ <b>بستن</b> — تیکت بسته می‌شود.\n"
    "✍️ <b>بستن با پیام</b> — پیامی که بعد از این بفرستید برای مشتری می‌رود و تیکت بسته می‌شود.\n"
    "🔁 <b>تکراری از…</b> — به مشتری گفته می‌شود در کدام تیکتش پیگیری می‌شود.\n"
    "🚫 <b>رد با دلیل</b> — دلیلی که می‌نویسید برای مشتری می‌رود."
)
MODE_PROMPTS = {
    MODE_CLOSE: "✍️ پیام پایانی تیکت #{tid} را بفرستید؛ برای مشتری می‌رود و بعد تیکت بسته می‌شود.",
    MODE_DUPLICATE: "🔁 شمارهٔ تیکتی از همین مشتری را بفرستید که #{tid} تکراریِ آن است (مثلاً <code>12</code>).",
    MODE_REJECT: "🚫 دلیل رد تیکت #{tid} را بنویسید؛ برای مشتری می‌رود. یا «دلیل پیش‌فرض» را بزنید.",
}
# The default reason is what ``ticket_closing`` reads from its mark.
MODE_QUICK = {MODE_REJECT: (QuickAnswer("📄 دلیل پیش‌فرض", DEFAULT_MARK),)}
MODE_CODES = {"cm": MODE_CLOSE, "dp": MODE_DUPLICATE, "rj": MODE_REJECT}


async def _open_ticket(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> Ticket | None:
    """The ticket when it is still open and the caller is its staff; answers the tap otherwise."""
    (ticket_id,) = callback_ids(callback.data)
    ticket = await staff_ticket(session, db_user, ticket_id, is_reseller_bot=is_reseller_bot,
                                reseller_owner_id=reseller_owner_id)
    if ticket is None or ticket.status == TicketStatus.CLOSED.value:
        await callback.answer(feedback.NO_ACCESS if ticket is None else feedback.ALREADY_CLOSED, show_alert=True)
        return None
    return ticket


def close_menu_markup(tid: int) -> InlineKeyboardMarkup:
    """The ways to close ticket ``tid``, with the bot's own back button."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [close_button("✅ بستن", f"{PREFIX}:cx:{tid}"), button("✍️ بستن با پیام", f"{PREFIX}:cm:{tid}")],
        [button("🔁 تکراری از…", f"{PREFIX}:dp:{tid}"), button("🚫 رد با دلیل", f"{PREFIX}:rj:{tid}")],
        [kb.back_button(None, screen_callback(tid))],
    ])


@router.callback_query(F.data.regexp(rf"^{PREFIX}:cl:\d{{1,12}}$"))
async def close_menu(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    ticket = await _open_ticket(callback, session, db_user, is_reseller_bot=is_reseller_bot,
                                reseller_owner_id=reseller_owner_id)
    if ticket is None:
        return
    await callback.answer()
    await leave_screen(state)
    tid = int(ticket.id)
    await safe_edit_text(callback.message, CLOSE_TEXT.format(tid=tid), reply_markup=close_menu_markup(tid))


@router.callback_query(F.data.regexp(rf"^{PREFIX}:cx:\d{{1,12}}$"))
async def close_now(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    ticket = await _open_ticket(callback, session, db_user, is_reseller_bot=is_reseller_bot,
                                reseller_owner_id=reseller_owner_id)
    if ticket is None:
        return
    await close_ticket(session, ticket)
    await callback.answer(feedback.TICKET_CLOSED_DONE)
    await show_screen_in_place(callback, session, state, ticket)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:(cm|dp|rj):\d{{1,12}}$"))
async def close_with_text(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """Ask for the last message, the other ticket's number or the reason; the screen takes the reply."""
    ticket = await _open_ticket(callback, session, db_user, is_reseller_bot=is_reseller_bot,
                                reseller_owner_id=reseller_owner_id)
    if ticket is None:
        return
    await callback.answer()
    mode = MODE_CODES[(callback.data or "").split(":")[1]]
    tid = int(ticket.id)
    quick = MODE_QUICK.get(mode, ())
    rows = [*quick_answer_rows(quick), [kb.back_button(None, screen_callback(tid))]]
    await safe_edit_text(callback.message, MODE_PROMPTS[mode].format(tid=tid), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    screen_id = callback.message.message_id if callback.message else None
    await remember_screen(state, ticket, screen_id, 0, mode=mode)
    if screen_id is not None and quick:
        await remember_quick_answers(state, fsm_state=TicketScreenStates.focus, prompt_id=screen_id, answers=quick)
