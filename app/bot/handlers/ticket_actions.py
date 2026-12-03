"""Inline reply/close actions on Telegram ticket notification messages."""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.tg_utils import safe_edit_text
from app.bot.auth import is_platform_admin
from app.db.models import BotUser, Ticket, TicketMessage, TicketStatus
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm
from app.services.ticket_canned import fill_canned, get_canned, list_canned
from app.services.tickets import (
    add_internal_note,
    close_ticket,
    customer_visible,
    get_ticket,
    reply_ticket,
    staff_side_label,
)
from app.services.users import get_all_settings
from app.services import bot_feedback_texts as feedback

logger = logging.getLogger(__name__)
router = Router(name="ticket_actions")

NOTE_PROMPT = "📝 یادداشت داخلی را بنویسید (مشتری آن را نمی‌بیند و وضعیت تیکت عوض نمی‌شود):"
NOTE_SAVED = "📝 یادداشت داخلی ثبت شد."


class TicketActionStates(StatesGroup):
    reply = State()
    note = State()


async def _actor_role(
    session: AsyncSession,
    db_user: BotUser,
    ticket: Ticket,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> str | None:
    """Return 'staff' | 'owner' | None for this ticket."""
    shop_rid = getattr(ticket, "reseller_id", None)
    if is_platform_admin(db_user) and not is_reseller_bot:
        # Platform staff may only handle platform tickets — never shop tickets
        if shop_rid:
            return None
        return "staff"
    if ticket.user_id == db_user.id:
        return "owner"
    owner_id, profile = await load_reseller_actor(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not owner_id or not profile or not has_bot_perm(profile, "tickets"):
        return None
    if shop_rid is not None and int(shop_rid) == int(owner_id):
        return "staff"
    return None


def _thread_preview(
    ticket: Ticket,
    *,
    as_staff: bool,
    opener: BotUser | None = None,
) -> str:
    from app.services.formatting import info_block
    from app.services.notifications import _buyer_lines

    lines = [
        f"🎫 تیکت #{ticket.id} — {html.escape(ticket.subject or '')}",
        "",
    ]
    if as_staff:
        lines.append(info_block(_buyer_lines(opener)))
        lines.append("")
    messages = (ticket.messages or []) if as_staff else customer_visible(ticket.messages or [])
    for m in messages[-8:]:
        if as_staff:
            who = staff_side_label(m)
        else:
            who = "پشتیبانی" if m.is_staff else "شما"
        clip = " 📎" if m.attachment_file_id else ""
        lines.append(f"<b>{who}:</b> {html.escape(m.body or '')}{clip}")
    lines.append("")
    lines.append("پاسخ را بنویسید:")
    return "\n".join(lines)


@router.callback_query(F.data.startswith("tkt:reply:"))
async def tkt_reply_start(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    try:
        ticket_id = int((callback.data or "").rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    ticket = await get_ticket(session, ticket_id)
    if not ticket:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    role = await _actor_role(
        session,
        db_user,
        ticket,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not role:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    if ticket.status == TicketStatus.CLOSED.value:
        await callback.answer(feedback.TICKET_CLOSED, show_alert=True)
        return
    await callback.answer()
    as_staff = role == "staff"
    # Prefer reopening the staff tickets list after cancel when acting as staff.
    reopen = "res_tickets" if (as_staff and is_reseller_bot) else (
        "adm_tickets" if as_staff else "main"
    )
    await state.update_data(
        ticket_id=ticket.id, as_staff=as_staff, tkt_cancel_reopen=reopen
    )
    from app.bot.nav_input import ask_text

    opener = None
    if as_staff and ticket.user_id:
        opener = await session.get(BotUser, int(ticket.user_id))
    text = _thread_preview(ticket, as_staff=as_staff, opener=opener)
    canned = await list_canned(session, ticket.reseller_id) if as_staff else []
    await ask_text(
        callback,
        state,
        prompt=text,
        cancel_code="tkt_rpl",
        fsm_state=TicketActionStates.reply,
        edit=True,
        extra_inline=_staff_extra_markup(ticket, canned) if as_staff else None,
    )


async def _tkt_cancel_reopen(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    text: str,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    """Heal main KB and resend the previous tickets panel when possible."""
    from app.bot.nav_chrome import answer_staff_nav, heal_main_reply

    data = await state.get_data()
    reopen = str(data.get("tkt_cancel_reopen") or "main")
    try:
        await state.clear()
    except Exception:
        logger.debug("_tkt_cancel_reopen: ignored failure", exc_info=True)
    if reopen == "adm_tickets":
        from app.bot.handlers.admin import _present_admin_tickets_list

        async def _reopen(msg, sess, user, st, **_kw):
            await _present_admin_tickets_list(msg, sess, edit=False)

        await answer_staff_nav(
            message,
            session,
            db_user,
            text=text,
            classic=None,
            state=None,
            reopen_panel=_reopen,
            is_reseller_bot=False,
            reseller_owner_id=None,
        )
        return
    if reopen == "res_tickets":
        from app.bot.handlers.reseller import present_reseller_tickets_list

        async def _reopen_res(msg, sess, user, st, **_kw):
            await present_reseller_tickets_list(
                msg,
                sess,
                user,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )

        await answer_staff_nav(
            message,
            session,
            db_user,
            text=text,
            classic=None,
            state=None,
            reopen_panel=_reopen_res,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    await heal_main_reply(
        message,
        session,
        db_user,
        text=text,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )


@router.message(TicketActionStates.reply)
async def tkt_reply_body(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.menu_nav import restore_main_reply
    from app.bot.nav_input import finish_text_step, try_legacy_cancel

    if kb.is_cancel_text(message.text):
        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await _tkt_cancel_reopen(
            message,
            session,
            db_user,
            state,
            text=feedback.CANCELLED,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    body = (message.text or "").strip()
    if not body:
        await message.answer("پاسخ را به‌صورت متن بفرستید.")
        return
    data = await state.get_data()
    ticket = await session.get(Ticket, data.get("ticket_id"))
    if not ticket:
        await restore_main_reply(
            message,
            session,
            db_user,
            text="تیکت نامعتبر",
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    if ticket.status == TicketStatus.CLOSED.value:
        await restore_main_reply(
            message,
            session,
            db_user,
            text=feedback.TICKET_ALREADY_CLOSED,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    as_staff = bool(data.get("as_staff"))
    # Re-validate staff ACL on every reply (role may have changed mid-FSM)
    if as_staff:
        role = await _actor_role(
            session,
            db_user,
            ticket,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        if role != "staff":
            await restore_main_reply(
                message,
                session,
                db_user,
                text=feedback.NO_ACCESS_REPLY,
                state=state,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )
            return
    elif ticket.user_id != db_user.id:
        await restore_main_reply(
            message,
            session,
            db_user,
            text=feedback.NO_ACCESS_REPLY,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    await reply_ticket(session, ticket, body, db_user.telegram_id, is_staff=as_staff)
    try:
        from app.services.notifications import notify_ticket_message

        await notify_ticket_message(
            message.bot,
            session,
            ticket_id=ticket.id,
            subject=ticket.subject,
            body=body,
            from_staff=as_staff,
            ticket_user_id=ticket.user_id,
            actor_name=db_user.full_name or db_user.username,
            ticket_reseller_id=ticket.reseller_id,
        )
    except Exception:
        logger.debug("tkt_reply_body: ignored failure", exc_info=True)
    if as_staff:
        await _tkt_cancel_reopen(
            message,
            session,
            db_user,
            state,
            text=feedback.SENT,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    await finish_text_step(
        message,
        state,
        text=feedback.SENT,
        inline=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(await get_all_settings(session), "support:list")]]),
        keep_input=True,
    )


@router.callback_query(F.data.startswith("tkt:close:"))
async def tkt_close(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    try:
        ticket_id = int((callback.data or "").rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    ticket = await get_ticket(session, ticket_id)
    if not ticket:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    role = await _actor_role(
        session,
        db_user,
        ticket,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not role:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    if ticket.status == TicketStatus.CLOSED.value:
        await callback.answer(feedback.ALREADY_CLOSED, show_alert=True)
        await _drop_ticket_buttons(callback, ticket_id)
        return
    await close_ticket(session, ticket)
    await callback.answer(feedback.TICKET_CLOSED_DONE, show_alert=True)
    await _drop_ticket_buttons(callback, ticket_id)


async def _drop_ticket_buttons(callback: CallbackQuery, ticket_id: int) -> None:
    """Remove the closed ticket's reply/close buttons; a list keeps its other rows and «بازگشت»."""
    message = callback.message
    markup = getattr(message, "reply_markup", None) if message else None
    if message is None or markup is None:
        return
    suffix = f":{int(ticket_id)}"
    rows = [
        row
        for row in markup.inline_keyboard
        if not any((b.callback_data or "").startswith("tkt:") and (b.callback_data or "").endswith(suffix) for b in row)
    ]
    try:
        await message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
    except TelegramBadRequest:
        logger.debug("ticket buttons already gone", exc_info=True)


ATTACHMENT_BUTTONS = 5


def _staff_extra_markup(ticket: Ticket, replies: list) -> InlineKeyboardMarkup | None:
    """Under a staff reply prompt: the latest customer attachments, then the desk's canned replies."""
    attached = [m for m in (ticket.messages or []) if m.attachment_file_id and not m.is_staff][-ATTACHMENT_BUTTONS:]
    rows = [[InlineKeyboardButton(text=f"📎 پیوست {m.attachment_name or ''}"[:40].strip(), callback_data=f"tkt:att:{m.id}")]
            for m in attached]
    canned = _canned_markup(ticket.id, replies)
    if canned is not None:
        rows.extend(canned.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


@router.callback_query(F.data.regexp(r"^tkt:att:\d{1,12}$"))
async def tkt_attachment(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
):
    """Send a customer's attachment to this ticket's staff, through the same bot that received it."""
    message = await session.get(TicketMessage, int((callback.data or "").rsplit(":", 1)[-1]))
    ticket = await get_ticket(session, int(message.ticket_id)) if message and message.attachment_file_id else None
    role = await _actor_role(
        session, db_user, ticket, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    ) if ticket else None
    if role != "staff":
        await callback.answer(feedback.NO_ACCESS if ticket else feedback.NOT_FOUND, show_alert=True)
        return
    caption = f"📎 تیکت #{int(ticket.id)}"
    try:
        if message.attachment_kind == "photo":
            await callback.bot.send_photo(callback.from_user.id, message.attachment_file_id, caption=caption)
        else:
            await callback.bot.send_document(callback.from_user.id, message.attachment_file_id, caption=caption)
    except TelegramAPIError:
        logger.warning("ticket attachment could not be sent message=%s", message.id, exc_info=True)
        await callback.answer("فایل در دسترس نیست", show_alert=True)
        return
    await callback.answer()


def _canned_markup(ticket_id: int, replies: list) -> InlineKeyboardMarkup | None:
    """The desk's canned replies under a staff reply prompt, two per row."""
    buttons = [
        InlineKeyboardButton(text=f"📋 {reply.title}"[:40], callback_data=f"tkt:cr:{int(ticket_id)}:{int(reply.id)}")
        for reply in replies
    ]
    if not buttons:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[buttons[i:i + 2] for i in range(0, len(buttons), 2)])


async def _staff_canned(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **ctx):
    """(ticket, reply) when the caller is this ticket's staff and the reply is its desk's; None after a denial."""
    _, _, raw_ticket, raw_reply = (callback.data or "").split(":")
    ticket = await get_ticket(session, int(raw_ticket))
    role = await _actor_role(session, db_user, ticket, **ctx) if ticket else None
    reply = await get_canned(session, ticket.reseller_id, int(raw_reply)) if role == "staff" else None
    if reply is None:
        await callback.answer(feedback.NO_ACCESS if ticket else feedback.NOT_FOUND, show_alert=True)
        return None
    if ticket.status == TicketStatus.CLOSED.value:
        await callback.answer(feedback.TICKET_CLOSED, show_alert=True)
        return None
    return ticket, reply


@router.callback_query(F.data.regexp(r"^tkt:cr:\d{1,12}:\d{1,12}$"))
async def tkt_canned_preview(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
):
    """Show the filled canned reply before it goes to the customer."""
    found = await _staff_canned(callback, session, db_user, is_reseller_bot=is_reseller_bot,
                                reseller_owner_id=reseller_owner_id)
    if found is None:
        return
    ticket, reply = found
    await callback.answer()
    text = await fill_canned(session, reply, ticket)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ ارسال برای مشتری", callback_data=f"tkt:crs:{ticket.id}:{reply.id}")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data=f"tkt:reply:{ticket.id}")],
    ])
    if callback.message:
        await safe_edit_text(callback.message, f"📋 <b>{html.escape(reply.title)}</b>\n\n{html.escape(text)}",
                             reply_markup=markup)


@router.callback_query(F.data.regexp(r"^tkt:crs:\d{1,12}:\d{1,12}$"))
async def tkt_canned_send(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
):
    """Send the canned reply as this staff member's answer, the same way a typed reply goes."""
    found = await _staff_canned(callback, session, db_user, is_reseller_bot=is_reseller_bot,
                                reseller_owner_id=reseller_owner_id)
    if found is None:
        return
    ticket, reply = found
    body = await fill_canned(session, reply, ticket)
    await reply_ticket(session, ticket, body, db_user.telegram_id, is_staff=True)
    await state.clear()
    await callback.answer(feedback.SENT)
    try:
        from app.services.notifications import notify_ticket_message

        await notify_ticket_message(
            callback.bot, session, ticket_id=ticket.id, subject=ticket.subject, body=body, from_staff=True,
            ticket_user_id=ticket.user_id, actor_name=db_user.full_name or db_user.username,
            ticket_reseller_id=ticket.reseller_id,
        )
    except TelegramAPIError:
        logger.warning("canned reply saved but the customer notice failed ticket=%s", ticket.id, exc_info=True)
    if callback.message:
        await safe_edit_text(callback.message, f"✅ پاسخ «{html.escape(reply.title)}» برای مشتری فرستاده شد.")


@router.callback_query(F.data.regexp(r"^tkt:note:\d{1,12}$"))
async def tkt_note_start(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Staff only: ask for a note the customer never sees."""
    ticket = await get_ticket(session, int((callback.data or "").rsplit(":", 1)[-1]))
    role = await _actor_role(
        session, db_user, ticket, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    ) if ticket else None
    if role != "staff":
        await callback.answer(feedback.NO_ACCESS if ticket else feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    reopen = "res_tickets" if is_reseller_bot else "adm_tickets"
    await state.update_data(ticket_id=ticket.id, tkt_cancel_reopen=reopen)
    from app.bot.nav_input import ask_text

    opener = await session.get(BotUser, int(ticket.user_id)) if ticket.user_id else None
    preview = _thread_preview(ticket, as_staff=True, opener=opener).rsplit("\n", 1)[0]
    await ask_text(
        callback,
        state,
        prompt=preview + "\n" + NOTE_PROMPT,
        cancel_code="tkt_rpl",
        fsm_state=TicketActionStates.note,
        edit=True,
    )


@router.message(TicketActionStates.note)
async def tkt_note_body(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Save the note after checking, again, that the writer is this ticket's staff."""
    from app.bot.nav_input import finish_text_step, try_legacy_cancel

    if kb.is_cancel_text(message.text):
        if await try_legacy_cancel(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        ):
            return
        await _tkt_cancel_reopen(message, session, db_user, state, text=feedback.CANCELLED,
                                 is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
        return
    data = await state.get_data()
    ticket = await get_ticket(session, int(data.get("ticket_id") or 0))
    role = await _actor_role(
        session, db_user, ticket, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    ) if ticket else None
    if role != "staff":
        await state.clear()
        await message.answer(feedback.NO_ACCESS)
        return
    try:
        await add_internal_note(session, ticket, message.text or "", int(db_user.telegram_id))
    except ValueError as exc:
        await message.answer(html.escape(str(exc)))
        return
    await state.clear()
    await finish_text_step(message, state, text=NOTE_SAVED, keep_input=True)


def _register_ticket_cancel_codes() -> None:
    from app.bot.nav_input import CancelEntry, register_cancel_code

    async def _reopen_ticket_reply(message, session, db_user, state, **kw):
        await _tkt_cancel_reopen(
            message,
            session,
            db_user,
            state,
            text=feedback.CANCELLED,
            is_reseller_bot=kw.get("is_reseller_bot", False),
            reseller_owner_id=kw.get("reseller_owner_id"),
        )

    register_cancel_code("tkt_rpl", CancelEntry(reopen=_reopen_ticket_reply))


_register_ticket_cancel_codes()
