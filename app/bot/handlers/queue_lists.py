"""Paged staff lists behind the hub queue badges: receipts, tickets and cancellation requests.

Each list pages through the same ``operator_queues`` definition the badge counts, so its header
total equals the badge and every counted item can be reached. Callback data names the side
(``p`` platform, ``s`` shop) and a page; the shop is always re-resolved from the actor and the
side's permission is checked on every tap.
"""
from __future__ import annotations

import html
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.admin_menu_entries import SALES_HUB_CALLBACK, USERS_HUB_CALLBACK
from app.bot.auth import is_platform_admin, require_bot_owner
from app.bot.handlers.ticket_screen import screen_callback
from app.bot.nav_inline import present_inline_only, with_inline_back
from app.bot.panel_ticket_entries import panel_tickets_button
from app.bot.reseller_hub_groups import back_callback_for
from app.bot.tg_utils import safe_edit_text
from app.bot.view_switch import ViewOption, html_screen_rich, with_keyboard_switch
from app.config import get_settings
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import operator_queues as queues
from app.services.chat_records import keep_sent
from app.services.formatting import bot_user_ticket_who, format_toman, format_user_label
from app.services.numbers import to_fa_digits
from app.services.payment_receipts import CAPTION_LIMIT, receipt_file_id
from app.services.receipt_texts import staff_text_note
from app.services.rich_text import visible_text
from app.services.payment_review_messages import remember_review_message, sync_review_messages
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm
from app.services.service_cancellations import STATUS_LABELS
from app.services.ticket_buttons import answer_button, close_button
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)
router = Router(name="queue_lists")

PLATFORM = "p"
SHOP = "s"
RECEIPTS, TICKETS, CANCELLATIONS = "r", "t", "c"
WAITING, ANSWERED = "w", "a"
MAX_DB_ID = 2**31 - 1
SUBJECT_PREVIEW = 40
RECEIPT_GONE = "این رسید دیگر در صف بررسی نیست؛ احتمالاً تأیید یا رد شده است."
RECEIPT_SEND_FAILED = "ارسال رسید ناموفق بود؛ چند لحظه بعد دوباره بزنید."
CLEAR_BUTTON = "🧹 پاکسازی صف رسید"

# list kind -> shop permission
PERMISSIONS = {RECEIPTS: "payments", TICKETS: "tickets", CANCELLATIONS: "orders"}
# list kind -> (platform back, shop panel action whose group «بازگشت» leads to)
BACKS = {
    RECEIPTS: (SALES_HUB_CALLBACK, "res_payments"),
    TICKETS: (USERS_HUB_CALLBACK, "res_tickets"),
    CANCELLATIONS: ("nv:adm:home", "res_cancellations"),
}


@dataclass(frozen=True, slots=True)
class QueueScope:
    """Whose queue a list shows: ``shop_id=None`` is the platform."""

    side: str
    shop_id: int | None

    def back(self, kind: str) -> str:
        platform_back, shop_action = BACKS[kind]
        return platform_back if self.side == PLATFORM else back_callback_for(shop_action)


PLATFORM_SCOPE = QueueScope(PLATFORM, None)


def shop_scope(owner_id: int) -> QueueScope:
    return QueueScope(SHOP, int(owner_id))


def list_callback(scope: QueueScope, kind: str, page: int = 0, *, answered: bool = False) -> str:
    if kind == TICKETS:
        return f"oq:{scope.side}:t:{ANSWERED if answered else WAITING}:{int(page)}"
    return f"oq:{scope.side}:{kind}:{int(page)}"


def receipt_callback(scope: QueueScope, payment_id: int) -> str:
    return f"oq:{scope.side}:rv:{int(payment_id)}"


def clear_callback(scope: QueueScope, age: str | None = None, mode: str | None = None) -> str:
    """The receipt queue clear (``receipt_queue_clear``): the age picker, one age's confirmation, or the run."""
    return ":".join([f"oq:{scope.side}:rx", *(part for part in (age, mode) if part)])


def clear_row(scope: QueueScope) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=CLEAR_BUTTON, callback_data=clear_callback(scope))]


async def resolve_scope(
    session: AsyncSession, db_user: BotUser, side: str, kind: str, *,
    is_reseller_bot: bool, reseller_owner_id: int | None,
) -> QueueScope | None:
    """The actor's queue for ``side``, or ``None`` when they may not see it."""
    if side == PLATFORM:
        if is_reseller_bot or not is_platform_admin(db_user):
            return None
        if not await require_bot_owner(session, db_user, is_reseller_bot=False, notify=False):
            return None
        return PLATFORM_SCOPE
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile or not has_bot_perm(profile, PERMISSIONS[kind]):
        return None
    return shop_scope(int(owner_id))


async def _show(
    message: Message, text: str, markup: InlineKeyboardMarkup, *, edit: bool, tabs: Sequence[ViewOption] = ()
) -> None:
    """With ``tabs`` the list is a rich message holding them under its title; its text version
    carries them as the first keyboard rows."""
    rich = html_screen_rich(text, tabs) if tabs else None
    text_markup = with_keyboard_switch(markup, tabs) if tabs else None
    if edit:
        await safe_edit_text(message, text, reply_markup=markup, rich_message=rich, text_markup=text_markup)
    else:
        await present_inline_only(message, text=text, inline=markup, rich_message=rich, text_inline=text_markup)


def _page_line(page: queues.QueuePage) -> str:
    if page.pages <= 1:
        return ""
    return f"\nصفحهٔ {to_fa_digits(page.page + 1)} از {to_fa_digits(page.pages)}"


def _pager(page: queues.QueuePage, callback_for) -> list[InlineKeyboardButton]:
    row = []
    if page.has_previous:
        row.append(InlineKeyboardButton(text="◀️ قبلی", callback_data=callback_for(page.page - 1)))
    row.append(InlineKeyboardButton(text="🔄 به‌روزرسانی", callback_data=callback_for(page.page)))
    if page.has_next:
        row.append(InlineKeyboardButton(text="بعدی ▶️", callback_data=callback_for(page.page + 1)))
    return row


async def _markup(session: AsyncSession, rows: list, scope: QueueScope, kind: str) -> InlineKeyboardMarkup:
    ui = await get_all_settings(session)
    return with_inline_back(InlineKeyboardMarkup(inline_keyboard=rows), ui, scope.back(kind))


# Deleting the photo message leaves the receipt pending; only a decision takes it out of the queue.
RECEIPT_EXIT_HINT = "پاک‌کردن پیام، رسید را از صف خارج نمی‌کند؛ فقط «تأیید» یا «رد» آن را می‌بندد."


def receipt_category_callback(scope: QueueScope, category: str, page: int = 0) -> str:
    return f"oq:{scope.side}:rc:{category}:{int(page)}"


def psp_review_callback(scope: QueueScope, page: int = 0) -> str:
    return f"oq:{scope.side}:pr:{int(page)}"


def receipt_category_tabs(scope: QueueScope, counts: dict[str, int], *, current: str) -> list[ViewOption]:
    """«همه» and every category that has receipts waiting, each with its count; none when only one kind waits."""
    present = [cat for cat in queues.RECEIPT_CATEGORIES if counts.get(cat, 0) > 0 or cat == current]
    if len(present) < 2:
        return []
    every = queues.RECEIPT_CATEGORY_ALL
    return [
        ViewOption(f"📋 همه ({to_fa_digits(sum(counts.values()))})", receipt_category_callback(scope, every), current == every),
        *(
            ViewOption(
                f"{queues.RECEIPT_CATEGORY_LABELS[cat]} ({to_fa_digits(counts.get(cat, 0))})"[:64],
                receipt_category_callback(scope, cat),
                cat == current,
            )
            for cat in present
        ),
    ]


def _category_header(category: str | None, total: int) -> str:
    if category and category in queues.RECEIPT_CATEGORY_LABELS:
        label = queues.RECEIPT_CATEGORY_LABELS[category]
        return f"<b>{label} در انتظار بررسی: {to_fa_digits(total)}</b>\n"
    return f"🧾 <b>رسیدهای در انتظار بررسی: {to_fa_digits(total)}</b>\n"


async def _show_receipt_categories(
    message: Message,
    session: AsyncSession,
    scope: QueueScope,
    counts: dict[str, int],
    psp_reviews: int,
    *,
    edit: bool,
) -> None:
    total = sum(counts.values())
    lines = [f"🧾 <b>رسیدهای در انتظار بررسی: {to_fa_digits(total)}</b>\n"]
    rows: list[list[InlineKeyboardButton]] = []
    for cat in queues.RECEIPT_CATEGORIES:
        n = counts.get(cat, 0)
        if n <= 0:
            continue
        label = queues.RECEIPT_CATEGORY_LABELS[cat]
        lines.append(f"• {label}: <b>{to_fa_digits(n)}</b>")
        rows.append([InlineKeyboardButton(
            text=f"{label} ({to_fa_digits(n)})"[:64],
            callback_data=receipt_category_callback(scope, cat, 0),
        )])
    if total:
        rows.append([InlineKeyboardButton(
            text=f"📋 نمایش همه ({to_fa_digits(total)})",
            callback_data=receipt_category_callback(scope, queues.RECEIPT_CATEGORY_ALL, 0),
        )])
        rows.append(clear_row(scope))
    if psp_reviews:
        lines.append(f"\n⚠️ تسویه‌های درگاه در حال بررسی: <b>{to_fa_digits(psp_reviews)}</b>")
        rows.append([InlineKeyboardButton(
            text=f"⚠️ تسویه‌های درگاه در حال بررسی ({to_fa_digits(psp_reviews)})"[:64],
            callback_data=psp_review_callback(scope, 0),
        )])
    lines.append("\n<i>یک دسته را انتخاب کنید تا رسیدهای آن نمایش داده شود.</i>")
    await _show(message, "\n".join(lines), await _markup(session, rows, scope, RECEIPTS), edit=edit)


async def show_psp_reviews(
    message: Message, session: AsyncSession, scope: QueueScope, page: int = 0, *, edit: bool = True
) -> None:
    from app.services.psp_settlement_review import REVIEW_PREFIX, REVIEW_REASONS

    result = await queues.psp_review_settlements_page(session, shop_id=scope.shop_id, page=page)
    if not result.total:
        rows = [[InlineKeyboardButton(text="📂 دسته‌بندی رسیدها", callback_data=list_callback(scope, RECEIPTS, 0))]]
        await _show(
            message,
            "✅ تسویه‌ی درگاه در حال بررسی وجود ندارد.",
            await _markup(session, rows, scope, RECEIPTS),
            edit=edit,
        )
        return
    currency = get_settings().currency
    lines = [f"⚠️ <b>تسویه‌های درگاه در حال بررسی: {to_fa_digits(result.total)}</b>\n"]
    for settlement, user in result.items:
        amount = format_toman(settlement.amount, currency)
        raw_err = str(settlement.error_message or "")
        reason_key = raw_err[len(REVIEW_PREFIX):] if raw_err.startswith(REVIEW_PREFIX) else raw_err
        reason_text = REVIEW_REASONS.get(reason_key, reason_key)
        lines.append(
            f"• تسویه #{settlement.id} ({html.escape(str(settlement.provider))}) — {amount} — "
            f"{html.escape(format_user_label(user))}\n  <i>{html.escape(reason_text[:120])}</i>"
        )
    lines.append(_page_line(result))
    rows: list[list[InlineKeyboardButton]] = [
        _pager(result, lambda p: psp_review_callback(scope, p)),
        [InlineKeyboardButton(text="📂 دسته‌بندی رسیدها", callback_data=list_callback(scope, RECEIPTS, 0))],
    ]
    await _show(message, "\n".join(lines), await _markup(session, rows, scope, RECEIPTS), edit=edit)


async def show_receipts(
    message: Message,
    session: AsyncSession,
    scope: QueueScope,
    page: int = 0,
    *,
    category: str | None = None,
    edit: bool = True,
) -> None:
    if category is None and page == 0:
        counts = await queues.pending_receipt_category_counts(session, shop_id=scope.shop_id)
        psp_reviews = await queues.count_psp_review_settlements(session, shop_id=scope.shop_id)
        non_empty = [cat for cat, n in counts.items() if n > 0]
        if not non_empty and not psp_reviews:
            await _show(message, feedback.NO_PENDING_RECEIPT, await _markup(session, [], scope, RECEIPTS), edit=edit)
            return
        if len(non_empty) > 1 or psp_reviews > 0:
            await _show_receipt_categories(message, session, scope, counts, psp_reviews, edit=edit)
            return

    result = await queues.pending_receipts_page(session, shop_id=scope.shop_id, page=page, category=category)
    if not result.total:
        rows = (
            [[InlineKeyboardButton(text="📂 دسته‌بندی رسیدها", callback_data=list_callback(scope, RECEIPTS, 0))]]
            if category is not None
            else []
        )
        await _show(message, feedback.NO_PENDING_RECEIPT, await _markup(session, rows, scope, RECEIPTS), edit=edit)
        return
    currency = get_settings().currency
    lines = [_category_header(category, result.total)]
    rows = []
    for payment, user in result.items:
        amount = format_toman(payment.amount, currency)
        lines.append(f"#{payment.id} — {amount} — {html.escape(format_user_label(user))}")
        rows.append([InlineKeyboardButton(
            text=f"🧾 #{payment.id} · {amount}"[:64], callback_data=receipt_callback(scope, int(payment.id)),
        )])
    lines.append(_page_line(result))
    lines.append(f"\n<i>روی هر رسید بزنید تا خودش با دکمه‌های تأیید و رد بیاید.</i>\n<i>{RECEIPT_EXIT_HINT}</i>")
    pager_cb = (
        (lambda p: receipt_category_callback(scope, category, p))
        if category is not None
        else (lambda p: list_callback(scope, RECEIPTS, p))
    )
    rows.append(_pager(result, pager_cb))
    rows.append(clear_row(scope))
    tabs: list[ViewOption] = []
    if category is not None:
        rows.append([InlineKeyboardButton(text="📂 دسته‌بندی رسیدها", callback_data=list_callback(scope, RECEIPTS, 0))])
        counts = await queues.pending_receipt_category_counts(session, shop_id=scope.shop_id)
        tabs = receipt_category_tabs(scope, counts, current=category)
    await _show(message, "\n".join(lines), await _markup(session, rows, scope, RECEIPTS), edit=edit, tabs=tabs)


async def _send_review_copy(
    callback: CallbackQuery, chat_id: int, payment_id: int, *, photo: str | None, caption: str
) -> Message:
    markup = kb.payment_review(payment_id)
    if photo and len(visible_text(caption)) <= CAPTION_LIMIT:
        try:
            return await callback.bot.send_photo(chat_id, photo=photo, caption=caption, reply_markup=markup)
        except TelegramBadRequest:
            # A receipt sent as a file, or one this bot cannot read: review it from the caption alone.
            logger.warning("receipt %s could not be sent as a photo", payment_id, exc_info=True)
    elif photo:
        # The customer's texts do not fit under the photo: the photo goes first, then the text with the buttons.
        try:
            await callback.bot.send_photo(chat_id, photo=photo)
        except TelegramBadRequest:
            logger.warning("receipt %s could not be sent as a photo", payment_id, exc_info=True)
    return await callback.bot.send_message(chat_id, caption, reply_markup=markup)


async def send_receipt(callback: CallbackQuery, session: AsyncSession, scope: QueueScope, payment_id: int) -> bool:
    """Send one receipt for review; ``False`` when it has left this shop's queue."""
    found = await queues.pending_receipt_in_queue(session, shop_id=scope.shop_id, payment_id=payment_id)
    if found is None:
        return False
    payment, user = found
    caption = (
        f"رسید #{payment.id}\nکاربر: {format_user_label(user)}\n"
        f"مبلغ: {format_toman(payment.amount, get_settings().currency)}"
    )
    text_note = await staff_text_note(session, payment, scope.shop_id)
    if text_note:
        caption = f"{caption}\n\n{text_note}"
    photo = await receipt_file_id(session, payment, 0)
    chat_id = callback.from_user.id
    with keep_sent():  # a review item, never a temporary panel
        sent = await _send_review_copy(callback, chat_id, int(payment.id), photo=photo, caption=caption)
    # Registered like the notice copies, so a decision anywhere retires this copy too.
    await remember_review_message(session, int(payment.id), callback.bot, sent)
    await session.commit()
    # Decided while it was being sent: show the outcome on this copy right away.
    await sync_review_messages(session, int(payment.id), bot=callback.bot)
    return True


def ticket_tabs(scope: QueueScope, *, answered: bool, waiting: int, answered_count: int) -> list[ViewOption]:
    """Waiting and answered tickets as two tabs, each with its count; a switch starts at the first page."""
    return [
        ViewOption(f"🎫 در انتظار پاسخ ({to_fa_digits(waiting)})", list_callback(scope, TICKETS), not answered),
        ViewOption(
            f"💬 پاسخ‌داده‌شده ({to_fa_digits(answered_count)})",
            list_callback(scope, TICKETS, answered=True),
            answered,
        ),
    ]


def _ticket_row(scope: QueueScope, ticket_id: int, subject: str) -> list[InlineKeyboardButton]:
    """Platform staff open the ticket screen; a shop keeps its quick reply and close buttons."""
    if scope.side == SHOP:
        return [answer_button(f"💬 #{ticket_id}", f"tkt:reply:{ticket_id}"),
                close_button(f"🗃 بستن #{ticket_id}", f"tkt:close:{ticket_id}")]
    return [InlineKeyboardButton(text=f"#{ticket_id} {subject[:24]}"[:64], callback_data=screen_callback(ticket_id))]


async def show_tickets(
    message: Message, session: AsyncSession, scope: QueueScope, page: int = 0, *,
    answered: bool = False, edit: bool = True,
) -> None:
    result = await queues.tickets_page(session, shop_id=scope.shop_id, page=page, answered=answered)
    other = await queues.count_tickets(session, shop_id=scope.shop_id, answered=not answered)
    title = "💬 پاسخ‌داده‌شده، در انتظار مشتری" if answered else "🎫 تیکت‌های در انتظار پاسخ"
    lines = [f"<b>{title}: {to_fa_digits(result.total)}</b>\n"]
    rows: list[list[InlineKeyboardButton]] = []
    for ticket, user in result.items:
        who = html.escape(bot_user_ticket_who(user, fallback_id=int(ticket.user_id)))
        lines.append(f"#{ticket.id} — {html.escape((ticket.subject or '')[:SUBJECT_PREVIEW])} — {who}")
        rows.append(_ticket_row(scope, int(ticket.id), ticket.subject or ""))
    if not result.items:
        lines.append("موردی نیست. ✅")
    lines.append(_page_line(result))
    if result.total:
        rows.append(_pager(result, lambda p: list_callback(scope, TICKETS, p, answered=answered)))
    rows.append([panel_tickets_button(is_platform=scope.side == PLATFORM)])
    waiting, done = (other, result.total) if answered else (result.total, other)
    tabs = ticket_tabs(scope, answered=answered, waiting=waiting, answered_count=done)
    await _show(message, "\n".join(lines), await _markup(session, rows, scope, TICKETS), edit=edit, tabs=tabs)


async def show_cancellations(
    message: Message, session: AsyncSession, scope: QueueScope, page: int = 0, *, edit: bool = True
) -> None:
    result = await queues.open_cancellations_page(session, shop_id=scope.shop_id, page=page)
    if not result.total:
        await _show(
            message, feedback.NO_PENDING_CANCELLATION, await _markup(session, [], scope, CANCELLATIONS), edit=edit
        )
        return
    view = "adm" if scope.side == PLATFORM else "res"
    lines = [f"📝 <b>درخواست‌های لغو در انتظار: {to_fa_digits(result.total)}</b>\n"]
    rows: list[list[InlineKeyboardButton]] = []
    for request, pg_username in result.items:
        who = f" ({html.escape(str(pg_username))})" if pg_username else ""
        status = STATUS_LABELS.get(request.status, request.status)
        lines.append(f"#{request.id} — سرویس {request.service_id}{who} — {status}")
        rows.append([InlineKeyboardButton(text=f"📝 #{request.id}", callback_data=f"{view}:cancel:view:{request.id}")])
    lines.append(_page_line(result))
    lines.append("\n<i>یکی را برای تأیید یا رد انتخاب کنید.</i>")
    rows.append(_pager(result, lambda p: list_callback(scope, CANCELLATIONS, p)))
    await _show(message, "\n".join(lines), await _markup(session, rows, scope, CANCELLATIONS), edit=edit)


LIST_PATTERN = re.compile(r"^oq:([ps]):(r|c|t:[wa]):(\d{1,4})$")
RECEIPT_CATEGORY_PATTERN = re.compile(r"^oq:([ps]):rc:(all|purchase|renew|wallet|addon|reseller):(\d{1,4})$")
PSP_REVIEW_PATTERN = re.compile(r"^oq:([ps]):pr:(\d{1,4})$")
RECEIPT_PATTERN = re.compile(r"^oq:([ps]):rv:(\d{1,10})$")


@router.callback_query(F.data.regexp(RECEIPT_CATEGORY_PATTERN))
async def open_receipt_category(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    side, category, raw_page = RECEIPT_CATEGORY_PATTERN.match(callback.data or "").groups()
    scope = await resolve_scope(
        session, db_user, side, RECEIPTS, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if scope is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await show_receipts(callback.message, session, scope, int(raw_page), category=category)


@router.callback_query(F.data.regexp(PSP_REVIEW_PATTERN))
async def open_psp_reviews(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    side, raw_page = PSP_REVIEW_PATTERN.match(callback.data or "").groups()
    scope = await resolve_scope(
        session, db_user, side, RECEIPTS, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if scope is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await show_psp_reviews(callback.message, session, scope, int(raw_page))


@router.callback_query(F.data.regexp(LIST_PATTERN))
async def open_list(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    side, kind, raw_page = LIST_PATTERN.match(callback.data or "").groups()
    scope = await resolve_scope(
        session, db_user, side, kind[0], is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if scope is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    if not callback.message:
        return
    page = int(raw_page)
    if kind == RECEIPTS:
        await show_receipts(callback.message, session, scope, page)
    elif kind == CANCELLATIONS:
        await show_cancellations(callback.message, session, scope, page)
    else:
        await show_tickets(callback.message, session, scope, page, answered=kind.endswith(ANSWERED))


@router.callback_query(F.data.regexp(RECEIPT_PATTERN))
async def open_receipt(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    side, raw_id = RECEIPT_PATTERN.match(callback.data or "").groups()
    scope = await resolve_scope(
        session, db_user, side, RECEIPTS, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if scope is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    payment_id = int(raw_id)
    try:
        sent = payment_id <= MAX_DB_ID and await send_receipt(callback, session, scope, payment_id)
    except TelegramAPIError:
        logger.warning("receipt %s could not be sent", payment_id, exc_info=True)
        await callback.answer(RECEIPT_SEND_FAILED, show_alert=True)
        return
    if not sent:
        await callback.answer(RECEIPT_GONE, show_alert=True)
        if callback.message:
            await show_receipts(callback.message, session, scope)
        return
    await callback.answer()
