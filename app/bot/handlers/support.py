from __future__ import annotations

import html
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.soft_callback import is_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Ticket, TicketStatus
from app.services.faq import current_shop_has_faq
from app.services.formatting import format_message, ticket_status_fa
from app.services.support_contacts import (
    active_support_contacts,
    parse_support_contacts,
    support_chat_url,
)
from app.services.customer_support import (
    DOCUMENT,
    DOCUMENT_TYPES,
    PHOTO,
    SupportActor,
    SupportError,
    body_with_attachment,
    check_attachment,
    can_reopen,
    SUBJECT_PROMPT,
    clean_subject,
    mark_answers_seen,
    open_customer_ticket,
    reply_customer_ticket,
)
from app.services.ticket_buttons import answer_button, two_columns
from app.services.ticket_categories import CategoryError, desk_category_id, list_categories
from app.services.rich_screens import TICKET_THREAD, shows_rich
from app.services.ticket_rules import TICKETS_CLOSED_TEXT, ticket_rules
from app.services.ticket_thread_view import ticket_thread_rich
from app.services.tickets import TicketAttachment, customer_visible, get_ticket, list_user_tickets
from app.services.users import current_shop_reseller_id, get_all_settings
from app.services import bot_feedback_texts as feedback
from app.services.screen_titles import screen_title_raw
import logging

logger = logging.getLogger(__name__)

router = Router(name="support")

# The list is two buttons to a row, so each ticket's status is a mark instead of a word.
TICKET_LIST_MARK = {
    TicketStatus.OPEN.value: "⏳",
    TicketStatus.ANSWERED.value: "💬",
    TicketStatus.CLOSED.value: "⚪️",
}
TICKET_LIST_LEGEND = "<i>⏳ در انتظار پاسخ · 💬 پاسخ داده شد · ⚪️ بسته</i>"

class SupportStates(StatesGroup):
    subject = State()
    body = State()
    reply = State()

def message_attachment(message: Message) -> TicketAttachment | None:
    """The customer's photo or file, as the bot's file id; None for a text message.

    A file of a type staff cannot open safely gets the kind «other», which the desk's rules refuse.
    """
    if message.photo:
        photo = message.photo[-1]
        return TicketAttachment(photo.file_id, PHOTO, None, int(photo.file_size or 1))
    document = message.document
    if document is not None:
        kind = DOCUMENT if (document.mime_type or "") in DOCUMENT_TYPES else "other"
        return TicketAttachment(document.file_id, kind, document.file_name, int(document.file_size or 1))
    return None


def _active_contacts_from_ui(ui: dict) -> list[dict]:
    return active_support_contacts(parse_support_contacts(ui.get("support_contacts")))

@router.callback_query(F.data == "support:home")
async def support_home(callback: CallbackQuery, session: AsyncSession):
    from app.services.rich_text import outbound_setting_text

    await callback.answer()
    ui = await get_all_settings(session)
    contacts = _active_contacts_from_ui(ui)

    default_support = "تیکت جدید بسازید یا تیکت‌های قبلی را ببینید."
    text, send_kw = outbound_setting_text(
        ui.get("support_text") or default_support,
        title_raw=screen_title_raw(ui, "c.support"),
    )
    if callback.message:
        from app.bot.nav_inline import support_hub_keyboard

        contact_rows: list[list[InlineKeyboardButton]] = []
        for c in contacts:
            url = support_chat_url(c.get("telegram") or "")
            title = c.get("title") or "پشتیبان"
            if url:
                contact_rows.append(
                    [InlineKeyboardButton(text=f"💬 گفتگو با {title}", url=url)]
                )
        await safe_edit_text(
            callback.message,
            text,
            reply_markup=support_hub_keyboard(
                ui, contact_rows=contact_rows or None, show_faq=await current_shop_has_faq(session)
            ),
            **send_kw,
        )
        return

@router.callback_query(F.data == "support:tickets")
async def support_tickets_home(callback: CallbackQuery, session: AsyncSession):
    from app.bot.nav_inline import support_hub_keyboard
    from app.services.rich_text import outbound_setting_text

    await callback.answer()
    ui = await get_all_settings(session)
    text, send_kw = outbound_setting_text(
        ui.get("support_text") or "پیام خود را بنویسید؛ تیم پشتیبانی پاسخ می‌دهد.",
        title="🎧 پشتیبانی — تیکت",
    )
    if callback.message:
        await safe_edit_text(
            callback.message,
            text,
            reply_markup=support_hub_keyboard(ui),
            **send_kw,
        )
        return

@router.callback_query(F.data == "support:new")
async def support_new(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    if not ticket_rules(await get_all_settings(session)).accepts_new:
        await callback.answer(TICKETS_CLOSED_TEXT, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await ask_category_or_subject(callback, session, state, edit=True)


async def ask_category_or_subject(target, session: AsyncSession, state: FSMContext, *, edit: bool) -> None:
    """First step of a new ticket: the desk's categories when it has any, else the subject."""
    from app.bot.nav_input import ask_text

    await state.update_data(category_id=None)
    categories = await list_categories(session, current_shop_reseller_id())
    if categories:
        buttons = [InlineKeyboardButton(text=c.title, callback_data=f"support:cat:{c.id}") for c in categories]
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
        rows.append([kb.back_button(await get_all_settings(session), "nv:s:home")])
        message = target.message if is_tap(target) else target
        text, markup = "دستهٔ تیکت را انتخاب کنید:", InlineKeyboardMarkup(inline_keyboard=rows)
        if edit:
            await safe_edit_text(message, text, reply_markup=markup)
        else:
            await message.answer(text, reply_markup=markup)
        return
    await ask_text(target, state, prompt=SUBJECT_PROMPT, cancel_code="s_subj",
                   fsm_state=SupportStates.subject, edit=edit)


@router.callback_query(F.data.regexp(r"^support:cat:\d{1,12}$"))
async def support_category(callback: CallbackQuery, session: AsyncSession, state: FSMContext):
    """Keep the chosen category only when it is this bot's desk's, then ask the subject."""
    from app.bot.nav_input import ask_text

    try:
        category_id = await desk_category_id(session, current_shop_reseller_id(), callback.data.rsplit(":", 1)[-1])
    except CategoryError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    await state.update_data(category_id=category_id)
    await ask_text(callback, state, prompt=SUBJECT_PROMPT, cancel_code="s_subj",
                   fsm_state=SupportStates.subject, edit=True)

@router.message(SupportStates.subject)
async def support_subject(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    if kb.is_cancel_text(message.text):
        from app.bot.nav_input import try_legacy_cancel
        from app.bot.tg_utils import clear_fsm_with_reply

        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await clear_fsm_with_reply(
            message,
            state,
            session=session,
            db_user=db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    try:
        subject = clean_subject(message.text)
    except SupportError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(subject=subject)
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt="متن پیام را بنویسید:",
        cancel_code="s_body",
        fsm_state=SupportStates.body,
    )

@router.message(SupportStates.body)
async def support_body(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    if kb.is_cancel_text(message.text):
        from app.bot.nav_input import try_legacy_cancel
        from app.bot.tg_utils import clear_fsm_with_reply

        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await clear_fsm_with_reply(
            message,
            state,
            session=session,
            db_user=db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    rules = ticket_rules(await get_all_settings(session))
    attachment = message_attachment(message)
    try:
        check_attachment(attachment, rules)
        body = body_with_attachment(message.caption if attachment else message.text, attachment, rules)
    except SupportError as exc:
        await message.answer(str(exc))
        return
    data = await state.get_data()
    actor = SupportActor.of(db_user, shop_id=reseller_owner_id)
    try:
        ticket = await open_customer_ticket(
            session, actor, subject=data.get("subject") or "پشتیبانی", body=body, rules=rules,
            category=data.get("category_id"), attachment=attachment,
        )
    except SupportError as exc:
        # Too many open tickets or messages: the step ends with the reason.
        await state.clear()
        from app.bot.menu_nav import restore_main_reply

        await restore_main_reply(
            message, session, db_user, text=html.escape(str(exc)), state=state,
            is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
        )
        return
    delivered = 0
    try:
        from app.services.notifications import notify_new_ticket

        delivered = int(
            await notify_new_ticket(
                message.bot,
                session,
                ticket_id=ticket.id,
                subject=ticket.subject,
                user_name=db_user.full_name or db_user.username,
                ticket_user_id=db_user.id,
                ticket_reseller_id=ticket.reseller_id,
            )
            or 0
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "notify_new_ticket failed ticket_id=%s reseller_id=%s",
            ticket.id,
            ticket.reseller_id,
        )
    ok_body = f"تیکت <b>#{ticket.id}</b> با موفقیت ثبت شد.\nبه‌زودی پاسخ می‌دهیم."
    if is_reseller_bot and ticket.reseller_id and delivered <= 0:
        # Ticket is saved; staff DM may have failed (never /start on shop bot, etc.)
        import logging

        logging.getLogger(__name__).warning(
            "ticket saved but staff notify delivered=0 ticket_id=%s reseller_id=%s",
            ticket.id,
            ticket.reseller_id,
        )
    from app.bot.nav_input import finish_text_step

    # The success message turns the prompt into a panel that leads back to the customer's tickets.
    await finish_text_step(
        message, state, text=format_message("✅ تیکت ثبت شد", ok_body),
        inline=ticket_created_markup(int(ticket.id)), keep_input=True,
    )
    await state.clear()


def ticket_created_markup(ticket_id: int) -> InlineKeyboardMarkup:
    """Under «تیکت ثبت شد»: open the new ticket, or go back to the customer's tickets."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        answer_button("👁 نمایش تیکت", f"support:view:{int(ticket_id)}"),
        InlineKeyboardButton(text="🎫 تیکت‌های من", callback_data="support:list"),
    ]])

@router.callback_query(F.data == "support:list")
async def support_list(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    from app.bot.nav_inline import support_hub_keyboard

    await callback.answer()
    tickets = await list_user_tickets(session, db_user.id)
    ui = await get_all_settings(session)
    if not tickets:
        text = feedback.NO_TICKETS
        if callback.message:
            await safe_edit_text(
                callback.message,
                text,
                reply_markup=support_hub_keyboard(ui),
            )
        return
    rows = two_columns([
        InlineKeyboardButton(text=f"{TICKET_LIST_MARK.get(t.status, '')} #{t.id} {(t.subject or '')[:12]}".strip(),
                             callback_data=f"support:view:{t.id}")
        for t in tickets[:20]
    ])
    rows.append([kb.back_button(ui, "nv:s:home")])
    text = "📋 تیکت‌های شما:\n" + TICKET_LIST_LEGEND
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)

@router.callback_query(F.data.startswith("support:view:"))
async def support_view(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    ticket_id = int(callback.data.split(":")[-1])
    ticket = await get_ticket(session, ticket_id)
    if not ticket or ticket.user_id != db_user.id:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    # Shop isolation: only show tickets belonging to this bot's scope
    shop_rid = int(reseller_owner_id) if reseller_owner_id else None
    if shop_rid:
        if int(ticket.reseller_id or 0) != shop_rid:
            await callback.answer(feedback.NOT_FOUND, show_alert=True)
            return
    elif ticket.reseller_id:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    lines = [
        f"🎫 تیکت #{ticket.id} — {ticket_status_fa(ticket.status)}",
        f"<b>{html.escape(ticket.subject or '')}</b>",
        "",
    ]
    for m in customer_visible(ticket.messages)[-10:]:
        who = "پشتیبانی" if m.is_staff else "شما"
        clip = " 📎" if m.attachment_file_id else ""
        lines.append(f"<b>{who}:</b> {html.escape(m.body or '')}{clip}")
    preview = "\n".join(lines)
    if ticket.status == TicketStatus.CLOSED.value and not can_reopen(
        ticket, ticket_rules(await get_all_settings(session)), datetime.now(timezone.utc)
    ):
        back = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(await get_all_settings(session), "support:list")]])
        await safe_edit_text(
            callback.message, preview + "\n\n" + html.escape(feedback.TICKET_ALREADY_CLOSED), reply_markup=back
        )
        return
    ui = await get_all_settings(session)
    if shows_rich(ui, TICKET_THREAD):
        # The thread stays on screen as a table; «✍️ پاسخ» opens the reply step in a new message.
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [answer_button("✍️ پاسخ", f"support:rep:{ticket.id}"), kb.back_button(ui, "support:list")],
        ])
        rich = ticket_thread_rich(ticket, customer_visible(ticket.messages), status_text=ticket_status_fa(ticket.status))
        await safe_edit_text(callback.message, preview, reply_markup=markup, rich_message=rich)
        await mark_answers_seen(session, int(ticket.id))
        return
    # Breaks the import cycle support -> support_screen -> support (message_attachment).
    from app.bot.handlers.support_screen import show_customer_screen

    await show_customer_screen(callback, session, state, ticket)


@router.callback_query(F.data.regexp(r"^support:rep:\d{1,12}$"))
async def start_rich_thread_reply(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    reseller_owner_id: int | None = None,
):
    """Start the reply step under a rich thread; the ticket is re-checked against this customer and desk."""
    from app.bot.nav_input import ask_text

    ticket = await get_ticket(session, int(callback.data.rsplit(":", 1)[-1]))
    desk = int(reseller_owner_id) if reseller_owner_id else None
    if not ticket or ticket.user_id != db_user.id or (int(ticket.reseller_id) if ticket.reseller_id else None) != desk:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await state.update_data(ticket_id=ticket.id)
    await ask_text(callback, state, prompt="پاسخ خود را بنویسید یا انصراف بزنید:", cancel_code="s_reply",
                   fsm_state=SupportStates.reply, edit=False)

@router.message(SupportStates.reply)
async def support_reply(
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
        await restore_main_reply(
            message,
            session,
            db_user,
            text="بسته شد.",
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    data = await state.get_data()
    ticket = await session.get(Ticket, data.get("ticket_id"))
    if not ticket or ticket.user_id != db_user.id:
        await restore_main_reply(
            message,
            session,
            db_user,
            text="این تیکت پیدا نشد",
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    rules = ticket_rules(await get_all_settings(session))
    attachment = message_attachment(message)
    try:
        check_attachment(attachment, rules)
        body = body_with_attachment(message.caption if attachment else message.text, attachment, rules)
    except SupportError as exc:
        await message.answer(str(exc))
        return
    try:
        ticket = await reply_customer_ticket(
            session, SupportActor.of(db_user, shop_id=reseller_owner_id), int(ticket.id), body=body, rules=rules,
            attachment=attachment,
        )
    except SupportError as exc:
        # Closed, gone or over the message limit: the step ends with the reason.
        await restore_main_reply(
            message, session, db_user, text=html.escape(str(exc)), state=state,
            is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
        )
        return
    await state.clear()
    try:
        from app.services.notifications import notify_ticket_message

        await notify_ticket_message(
            message.bot,
            session,
            ticket_id=ticket.id,
            subject=ticket.subject,
            body=body,
            from_staff=False,
            ticket_user_id=ticket.user_id,
            actor_name=db_user.full_name or db_user.username,
            ticket_reseller_id=ticket.reseller_id,
        )
    except Exception:
        logger.debug("support_reply: ignored failure", exc_info=True)
    await finish_text_step(
        message,
        state,
        text="پاسخ ثبت شد.",
        inline=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(await get_all_settings(session), "support:list")]]),
        keep_input=True,
    )


def _register_support_cancel_codes() -> None:
    from app.bot.nav_input import CancelEntry, register_cancel_code

    async def _reopen_support(message, session, db_user, state, **_kw):
        from app.bot.handlers.reply_nav import open_support_home

        await open_support_home(message, session, db_user, state, push=False)

    register_cancel_code("s_subj", CancelEntry(reopen=_reopen_support))
    register_cancel_code("s_body", CancelEntry(reopen=_reopen_support))
    register_cancel_code("s_reply", CancelEntry(reopen=_reopen_support))


_register_support_cancel_codes()
