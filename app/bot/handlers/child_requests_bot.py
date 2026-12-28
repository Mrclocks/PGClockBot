"""Shop bot: what customers asked the representative for (approve, reject), and its settings for selling that.

The acting representative comes from the bot the update arrived on; ``child_application_desk`` and the decisions
check a request of a callback against its own shop on every tap.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.form_wizard import BotContext, Step, Wizard, register_wizard, start_callback
from app.bot.handlers.reseller_reps import child_manager
from app.bot.list_pages import PAGE_SUFFIX, Page, page_line, page_number, pager_row
from app.bot.nav_inline import present_nav_panel
from app.bot.nav_input import CLEAR_ANSWER
from app.bot.sub_representative_entries import PACKAGES_CALLBACK, PANEL_CALLBACK, REQUESTS_CALLBACK, SALES_CALLBACK
from app.config import get_settings
from app.services import child_application_decisions as decisions
from app.services import child_application_desk as desk
from app.services import child_sales as sales
from app.services.child_sales_fields import SALES_FIELDS, SalesField
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_number, format_toman
from app.services.user_errors import domain_error_text

logger = logging.getLogger(__name__)
router = Router(name="child_requests_bot")

PAGE_SIZE = 10
NO_ACCESS = "مدیریت زیرمجموعه برای این حساب فعال نیست"
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
EMPTY = "درخواست بازی نیست."
APPROVED = "✅ انجام شد و به خریدار خبر داده شد."
APPLYING = "⏳ پاسارگارد هنوز تأیید نکرده است؛ نتیجه خودکار پیگیری می‌شود."
REJECTED = "درخواست رد شد."
REFUNDED = "درخواست رد شد و {amount} به کیف پول خریدار برگشت."
ASK_REJECT = "درخواست #{number} رد شود؟ اگر پولی پرداخت شده باشد به کیف پول خریدار در ربات شما برمی‌گردد."
ASK_APPROVE = "درخواست #{number} تأیید شود؟"
COST = "هزینهٔ این حجم برای شما {amount} است که از کیف پولتان کم می‌شود و برنمی‌گردد."
SALES_INTRO = "مشتری‌ها در ربات شما پنل فروش می‌خرند و زیرمجموعهٔ شما می‌شوند."
NOT_ALLOWED_YET = "فروش پنل را مدیر اصلی هنوز باز نکرده است"
CLOSED_NOTE = "ℹ️ الان به مشتری‌ها نمایش داده نمی‌شود: فروش را روشن کنید و دست‌کم یک پلن روشن داشته باشید."
# Few enough values to switch in place; more open a picker.
SWITCH_VALUES = 2


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _money(amount: int) -> str:
    return format_toman(amount, get_settings().currency)


# ---------- requests ----------


def _short(card: desk.RequestCard) -> str:
    return f"{'🔄' if card.is_renewal else '🤝'} {card.buyer_name[:24]} — {card.package[:24]}"


def list_text(page: Page[desk.RequestCard]) -> str:
    lines = ["🤝 <b>درخواست‌های پنل فروش</b>", ""]
    lines += [
        f"• <b>{html.escape(card.buyer_name)}</b> — {html.escape(card.package)} — {card.status_label}" for card in page.items
    ] or [EMPTY]
    return "\n".join(lines) + page_line(page)


def list_markup(page: Page[desk.RequestCard]) -> InlineKeyboardMarkup:
    rows = kb.pack_long_list([_button(_short(card), f"{REQUESTS_CALLBACK}:v:{card.id}") for card in page.items])
    if pager := pager_row(page, REQUESTS_CALLBACK):
        rows.append(pager)
    rows.append([_button("⚙️ فروش در ربات", SALES_CALLBACK)])
    rows.append([kb.back_button(None, PANEL_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_text(card: desk.RequestCard) -> str:
    users = f"{format_number(card.users)} کاربر" if card.users else "کاربر نامحدود"
    days = f"{format_number(card.days)} روز" if card.days else "بدون پایان جدا"
    lines = [
        f"{'🔄 تمدید' if card.is_renewal else '🤝 درخواست'} <b>#{card.id}</b>",
        "",
        f"وضعیت: <b>{card.status_label}</b>",
        f"خریدار: <b>{html.escape(card.buyer_name)}</b> {html.escape(card.buyer_handle)}",
        f"پلن: <b>{html.escape(card.package)}</b>",
        f"مقدار: <b>{format_number(card.gb)} گیگ · {users} · {days}</b>",
        f"مبلغ: <b>{_money(card.amount) if card.amount else 'رایگان'}</b>",
    ]
    if card.wished_name:
        lines.append(f"نام کاربری: <code>{html.escape(card.wished_name)}</code>")
    if card.created_at:
        lines.append(f"تاریخ: {format_date(card.created_at, with_time=True)}")
    if card.cost:
        lines += ["", f"💳 {COST.format(amount=_money(card.cost))}"]
    if card.problem:
        lines += ["", f"⚠️ {html.escape(card.problem)}"]
    return "\n".join(lines)


def card_markup(card: desk.RequestCard) -> InlineKeyboardMarkup:
    rows = []
    if card.can_approve:
        rows.append([_button("✅ تأیید", f"{REQUESTS_CALLBACK}:ok:{card.id}")])
    if card.can_reject:
        rows.append([_button("❌ رد", f"{REQUESTS_CALLBACK}:no:{card.id}")])
    rows.append([kb.back_button(None, REQUESTS_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_list(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], index: int) -> None:
    listing = await desk.request_page(session, staff, page=index + 1, size=PAGE_SIZE)
    pager = listing.pager
    page = Page(items=listing.cards, index=pager["page"] - 1, count=pager["pages"], total=pager["total"])
    await present_nav_panel(callback.message, text=list_text(page), inline=list_markup(page))


async def _show_card(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], number: int, note: str = "") -> None:
    card = await desk.request_card(session, staff, number)
    text = card_text(card) + (f"\n\n{note}" if note else "")
    await present_nav_panel(callback.message, text=text, inline=card_markup(card))


async def _ask(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], action: str, number: int) -> None:
    """The question before a decision; the cost that was shown travels with the «yes», so a new price is refused."""
    card = await desk.request_card(session, staff, number)
    if action == "ok":
        text = ASK_APPROVE.format(number=card.id) + (f"\n{COST.format(amount=_money(card.cost))}" if card.cost else "")
        yes = _button("✅ تأیید", f"{REQUESTS_CALLBACK}:oky:{card.id}:{card.cost}")
    else:
        text, yes = ASK_REJECT.format(number=card.id), _button("❌ رد درخواست", f"{REQUESTS_CALLBACK}:noy:{card.id}")
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [yes], [kb.back_button(None, f"{REQUESTS_CALLBACK}:v:{card.id}")],
    ])
    await present_nav_panel(callback.message, text=text, inline=markup)


async def _decide(
    callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], action: str, number: int, cost: int
) -> None:
    reviewer = int(callback.from_user.id)
    if action == "oky":
        done = await decisions.approve(session, staff, number, expected_amount=cost, reviewer_tg=reviewer)
        note = APPROVED if done.is_done else APPLYING
    else:
        refunded = await decisions.reject(session, staff, number, reviewer_tg=reviewer)
        note = REFUNDED.format(amount=_money(refunded)) if refunded else REJECTED
    await _show_card(callback, session, staff, number, note)


async def _run_request(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], data: str) -> None:
    if data == REQUESTS_CALLBACK or PAGE_SUFFIX in data:
        await _show_list(callback, session, staff, page_number(data))
        return
    _prefix, action, raw_id, *rest = data.split(":")
    if action == "v":
        await _show_card(callback, session, staff, int(raw_id))
    elif action in ("ok", "no"):
        await _ask(callback, session, staff, action, int(raw_id))
    else:
        await _decide(callback, session, staff, action, int(raw_id), int(rest[0]) if rest else 0)


# ---------- settings ----------


def _terms(raw: str) -> str:
    text = raw.strip()
    if len(text) > sales.TERMS_MAX:
        raise ValueError(sales.TERMS_TOO_LONG)
    return "" if text == CLEAR_ANSWER.value else text


async def _save_terms(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    state = await sales.save_terms(session, staff, str(values["terms"]))
    return "قوانین ذخیره شد." if state.terms else "قوانین پاک شد."


TERMS_WIZARD = register_wizard(Wizard(
    key="kidterms", title="قوانین پنل فروش", intro="خریدار پیش از ثبت درخواست این متن را می‌بیند و می‌پذیرد.",
    steps=(Step("terms", "قوانین", "متن قوانین را بفرستید.", parse=_terms, quick=(CLEAR_ANSWER,)),),
    authorize=child_manager, submit=_save_terms, back=lambda _staff: SALES_CALLBACK,
    labels={"terms": lambda value: value or "ندارد"},
))


def _value_label(field: SalesField, state: sales.SalesState) -> str:
    return dict(field.choices).get(state.values[field.key], "—")


def sales_text(state: sales.SalesState) -> str:
    lines = ["⚙️ <b>فروش پنل در ربات</b>", SALES_INTRO, ""]
    lines += [f"{field.label}: <b>{_value_label(field, state)}</b>\n<i>{field.note}</i>" for field in SALES_FIELDS]
    lines.append(f"قوانین: <b>{'دارد' if state.terms else 'ندارد'}</b>")
    if not state.is_allowed:
        lines += ["", f"⚠️ {NOT_ALLOWED_YET}"]
    elif not state.is_open:
        lines += ["", CLOSED_NOTE]
    return "\n".join(lines)


def sales_markup(state: sales.SalesState) -> InlineKeyboardMarkup:
    rows = [
        [_button(f"{field.label}: {_value_label(field, state)}", f"{SALES_CALLBACK}:{index}")]
        for index, field in enumerate(SALES_FIELDS)
    ]
    rows.append([_button("📜 قوانین", start_callback(TERMS_WIZARD)), _button("📦 پلن‌ها", PACKAGES_CALLBACK)])
    rows.append([kb.back_button(None, PANEL_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _picker(index: int, field: SalesField, state: sales.SalesState) -> InlineKeyboardMarkup:
    buttons = [
        _button(f"{'✅ ' if value == state.values[field.key] else ''}{label}", f"{SALES_CALLBACK}:{index}:{value}")
        for value, label in field.choices
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*kb.pack_long_list(buttons), [kb.back_button(None, SALES_CALLBACK)]])


async def _run_sales(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], data: str) -> None:
    _prefix, *parts = data.split(":")
    state = await sales.sales_state(session, staff)
    if parts:
        index = int(parts[0])
        field = SALES_FIELDS[index]
        values = [value for value, _label in field.choices]
        if len(parts) == 1 and len(values) > SWITCH_VALUES:
            await present_nav_panel(callback.message, text=f"{field.label}\n<i>{field.note}</i>", inline=_picker(index, field, state))
            return
        chosen = parts[1] if len(parts) > 1 else next(value for value in values if value != state.values[field.key])
        state = await sales.save_sales(session, staff, {field.key: chosen})
    await present_nav_panel(callback.message, text=sales_text(state), inline=sales_markup(state))


_REQUEST_DATA = rf"^{REQUESTS_CALLBACK}({PAGE_SUFFIX}\d{{1,5}}|:(v|ok|no|noy):\d{{1,9}}|:oky:\d{{1,9}}:\d{{1,15}})?$"
_SALES_DATA = rf"^{SALES_CALLBACK}(:[0-{len(SALES_FIELDS) - 1}](:\d{{1,2}})?)?$"


@router.callback_query(F.data.regexp(_REQUEST_DATA) | F.data.regexp(_SALES_DATA))
async def child_requests_cb(
    callback: CallbackQuery, session: AsyncSession, db_user: Any,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await child_manager(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None or callback.message is None:
        await callback.answer(NO_ACCESS, show_alert=True)
        return
    data = str(callback.data)
    run = _run_sales if data.split(":")[0] == SALES_CALLBACK else _run_request
    try:
        await run(callback, session, staff, data)
    except (ValueError, PermissionError) as exc:
        await rollback_quiet(session)
        is_closed = str(exc) == sales.NOT_ALLOWED_YET
        await callback.answer(NOT_ALLOWED_YET if is_closed else domain_error_text(exc), show_alert=True)
        return
    except (SQLAlchemyError, OSError):
        logger.exception("sub-representative request action failed")
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    await callback.answer()
