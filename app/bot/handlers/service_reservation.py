"""Customer reservation of a plan for after the service runs out: see, choose, pay and cancel.

Every rule lives in ``service_reservations``; these handlers parse the callback, call it and show the
result. Paying needs a confirm screen that carries the price shown, so a price change is refused.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_message, format_toman
from app.services.plan_categories import shop_category_map
from app.services.redact import user_safe_error
from app.services.service_reservations import (
    AUTOMATION_ON,
    OTHER_CATEGORY_WARNING,
    ReservationChoice,
    ReservationScreen,
    cancel_reservation,
    create_reservation,
    reservation_payload,
    reservation_screen,
)
from app.services.users import current_shop_reseller_id, get_all_settings
from app.services.wallet import get_wallet_balance

router = Router(name="service_reservation")

TITLE = "📌 رزرو بسته"
EXPLAIN = (
    "سرویس: <code>{name}</code>\n\n"
    "پلنی را انتخاب کنید که بعد از تمام شدن حجم یا زمان این سرویس، یک بار خودکار فعال شود. "
    "مبلغ همین حالا از کیف پول همین فروشگاه پرداخت می‌شود و تا پیش از فعال شدن، با لغو رزرو برمی‌گردد."
)
NO_PLANS = "پلنی برای رزرو این سرویس در دسترس نیست."
OTHER_CATEGORY_MARK = "↪️ "
UNCATEGORIZED = "none"
UNCATEGORIZED_LABEL = "سایر"


def _back(service_id: int, ui: dict | None, target: str | None = None) -> list[InlineKeyboardButton]:
    return [kb.back_button(ui, target or f"svc:view:{int(service_id)}")]


async def _edit(callback: CallbackQuery, body: str, rows: list[list[InlineKeyboardButton]]) -> None:
    if callback.message:
        await safe_edit_text(
            callback.message, format_message(TITLE, body), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )


def _ids(data: str | None, count: int) -> list[int]:
    """The last ``count`` numeric parts of a callback; ValueError when one is missing or not a number."""
    parts = (data or "").split(":")[2:]
    if len(parts) != count or not all(p.isdigit() and len(p) <= 10 for p in parts):
        raise ValueError(feedback.INVALID)
    return [int(p) for p in parts]


def _plan_button(service_id: int, choice: ReservationChoice) -> list[InlineKeyboardButton]:
    mark = OTHER_CATEGORY_MARK if choice.other_category else ""
    return [InlineKeyboardButton(
        text=f"{mark}{choice.name} — {format_toman(choice.price)}",
        callback_data=f"svc:rsvq:{service_id}:{choice.plan_id}",
    )]


def _open_view(screen: ReservationScreen, ui: dict) -> tuple[str, list[list[InlineKeyboardButton]]]:
    data = reservation_payload(screen.reservation)
    lines = [
        f"سرویس: <code>{html.escape(screen.service_name)}</code>",
        f"پلن رزروشده: <b>{html.escape(data['plan_name'])}</b>",
        f"مبلغ پرداخت‌شده: <b>{format_toman(data['amount'])}</b>",
        f"وضعیت: {html.escape(data['status_label'])}",
    ]
    if data["other_category"]:
        lines.append(OTHER_CATEGORY_WARNING)
    rows = []
    if data["can_cancel"]:
        rows.append([InlineKeyboardButton(text="✖️ لغو رزرو و برگشت مبلغ", callback_data=f"svc:rsvx:{screen.service_id}")])
    rows.append(_back(screen.service_id, ui))
    return "\n".join(lines), rows


def _categories_used(choices: list[ReservationChoice]) -> list[int | None]:
    seen: list[int | None] = []
    for choice in choices:
        if choice.category_id not in seen:
            seen.append(choice.category_id)
    return seen


async def _choose_view(
    session: AsyncSession, screen: ReservationScreen, ui: dict
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    body = EXPLAIN.format(name=html.escape(screen.service_name))
    sid = screen.service_id
    if screen.blocked_reason:
        rows = [[InlineKeyboardButton(text="🔂 تمدید خودکار", callback_data=f"svc:auto:{sid}")]] if screen.blocked_reason == AUTOMATION_ON else []
        return f"{body}\n\n⚠️ {html.escape(screen.blocked_reason)}", [*rows, _back(sid, ui)]
    if not screen.choices:
        return f"{body}\n\n{NO_PLANS}", [_back(sid, ui)]
    used = _categories_used(screen.choices)
    if len(used) <= 1:
        return body, [*(_plan_button(sid, c) for c in screen.choices), _back(sid, ui)]
    categories = await shop_category_map(session)
    rows = []
    for category_id in used:
        category = categories.get(category_id) if category_id is not None else None
        label = kb._category_button_label(category) if category is not None else UNCATEGORIZED_LABEL
        code = UNCATEGORIZED if category_id is None else str(category_id)
        rows.append([InlineKeyboardButton(text=label, callback_data=f"svc:rsvc:{sid}:{code}")])
    return f"{body}\n\nابتدا دسته را انتخاب کنید. {OTHER_CATEGORY_MARK}یعنی دستهٔ دیگری غیر از دستهٔ این سرویس.", [*rows, _back(sid, ui)]


async def _load_screen(session: AsyncSession, db_user: BotUser, service_id: int) -> tuple[ReservationScreen, dict]:
    ui = await get_all_settings(session)
    return await reservation_screen(session, db_user, service_id, ui=ui), ui


async def show_reservation(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, service_id: int) -> None:
    screen, ui = await _load_screen(session, db_user, service_id)
    if screen.reservation is not None:
        body, rows = _open_view(screen, ui)
    else:
        body, rows = await _choose_view(session, screen, ui)
    await _edit(callback, body, rows)


@router.callback_query(F.data.regexp(r"^svc:rsv:\d{1,10}$"))
async def reservation_home(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        (service_id,) = _ids(callback.data, 1)
        await show_reservation(callback, session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.regexp(r"^svc:rsvc:\d{1,10}:(\d{1,10}|none)$"))
async def reservation_category(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    _prefix, _action, raw_id, code = (callback.data or "").split(":")
    service_id = int(raw_id)
    category_id = None if code == UNCATEGORIZED else int(code)
    try:
        screen, ui = await _load_screen(session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    plans = [c for c in screen.choices if c.category_id == category_id]
    if screen.reservation is not None or not plans:
        await callback.answer(feedback.NO_PLANS_IN_CATEGORY, show_alert=True)
        return
    await callback.answer()
    rows = [*(_plan_button(service_id, c) for c in plans), _back(service_id, ui, f"svc:rsv:{service_id}")]
    await _edit(callback, EXPLAIN.format(name=html.escape(screen.service_name)), rows)


@router.callback_query(F.data.regexp(r"^svc:rsvq:\d{1,10}:\d{1,10}$"))
async def reservation_confirm(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        service_id, plan_id = _ids(callback.data, 2)
        screen, ui = await _load_screen(session, db_user, service_id)
        choice = next((c for c in screen.choices if c.plan_id == plan_id), None)
        if screen.reservation is not None or choice is None:
            raise ValueError(screen.blocked_reason or "این پلن برای رزرو در دسترس نیست")
        balance = await get_wallet_balance(session, db_user, shop_id=current_shop_reseller_id())
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    lines = [
        f"سرویس: <code>{html.escape(screen.service_name)}</code>",
        f"پلن: <b>{html.escape(choice.name)}</b>",
        f"مبلغ: <b>{format_toman(choice.price)}</b> (همین حالا از کیف پول)",
        f"موجودی کیف پول: <b>{format_toman(max(0, balance))}</b>",
        "با تمام شدن حجم یا زمان سرویس، این پلن یک بار خودکار فعال می‌شود.",
    ]
    if choice.other_category:
        lines.append(f"⚠️ {OTHER_CATEGORY_WARNING}")
    rows = [
        [InlineKeyboardButton(text="✅ پرداخت و رزرو", callback_data=f"svc:rsvok:{service_id}:{plan_id}:{choice.price}")],
        _back(service_id, ui, f"svc:rsv:{service_id}"),
    ]
    await _edit(callback, "\n".join(lines), rows)


@router.callback_query(F.data.regexp(r"^svc:rsvok:\d{1,10}:\d{1,10}:\d{1,10}$"))
async def reservation_pay(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        service_id, plan_id, price = _ids(callback.data, 3)
        ui = await get_all_settings(session)
        await create_reservation(session, db_user, service_id, plan_id, ui=ui, expected_price=price)
        await show_reservation(callback, session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("رزرو شد")


@router.callback_query(F.data.regexp(r"^svc:rsvx:\d{1,10}$"))
async def reservation_cancel_ask(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        (service_id,) = _ids(callback.data, 1)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    rows = [
        [InlineKeyboardButton(text="✖️ بله، لغو شود", callback_data=f"svc:rsvxok:{service_id}")],
        _back(service_id, ui, f"svc:rsv:{service_id}"),
    ]
    await _edit(callback, "رزرو این سرویس لغو شود؟ مبلغ رزرو به کیف پول همین فروشگاه برمی‌گردد.", rows)


@router.callback_query(F.data.regexp(r"^svc:rsvxok:\d{1,10}$"))
async def reservation_cancel(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        (service_id,) = _ids(callback.data, 1)
        await cancel_reservation(session, db_user, service_id)
        await show_reservation(callback, session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("رزرو لغو شد و مبلغ به کیف پول برگشت")
