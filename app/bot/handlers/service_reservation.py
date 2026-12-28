"""Customer reservation of a plan for after the service runs out: see, choose, pay and cancel.

Every rule lives in ``service_reservations``; these handlers parse the callback, call it and show the
result. Paying needs a confirm screen that carries the price shown, so a price change is refused.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.nav_input import CancelEntry, ask_text, register_cancel_code
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.button_styles import resolve_category_button_style
from app.services.formatting import format_message, format_toman
from app.services.loyalty import list_available_discounts
from app.services.plan_categories import shop_category_map
from app.services.redact import user_safe_error
from app.services.service_reservations import (
    AUTOMATION_ON,
    OTHER_CATEGORY_WARNING,
    ReservationChoice,
    ReservationQuote,
    ReservationScreen,
    cancel_reservation,
    codes_offered,
    create_reservation,
    quote_with_code,
    reservation_payload,
    reservation_screen,
)
from app.services.users import current_shop_reseller_id, get_all_settings
from app.services.wallet import get_wallet_balance

router = Router(name="service_reservation")

TITLE = "📌 رزرو پلن"
EXPLAIN = (
    "سرویس: <code>{name}</code>\n\n"
    "پلنی را انتخاب کنید که بعد از تمام شدن حجم یا زمان این سرویس، یک بار خودکار فعال شود. "
    "مبلغ همین حالا از کیف پول همین فروشگاه پرداخت می‌شود و تا پیش از فعال شدن، با لغو رزرو برمی‌گردد."
)
NO_PLANS = "پلنی برای رزرو این سرویس در دسترس نیست."
OTHER_CATEGORY_MARK = "↪️ "
CODE_PROMPT = "🏷 کد تخفیف را بفرستید."
CODE_PROMPT_COUPONS = "🏷 یکی از تخفیف‌های باشگاه را بزنید یا کد تخفیف را بفرستید."
CODE_CANCEL = "svc_rsv_code"
# FSM data: the code accepted for one service and plan, until it is paid or the plan is opened again.
CODE_KEY = "reservation_code"
TARGET_KEY = "reservation_target"
COUPON_BUTTONS = 5
UNCATEGORIZED = "none"
UNCATEGORIZED_LABEL = "سایر"


class ReservationInput(StatesGroup):
    code = State()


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


def _plan_button(service_id: int, choice: ReservationChoice, ui: dict, categories: dict) -> list[InlineKeyboardButton]:
    mark = OTHER_CATEGORY_MARK if choice.other_category else ""
    return [InlineKeyboardButton(
        text=f"{mark}{choice.name} — {format_toman(choice.price)}",
        callback_data=f"svc:rsvq:{service_id}:{choice.plan_id}",
        style=kb.plan_color(ui, choice, categories),
    )]


def _open_view(screen: ReservationScreen, ui: dict) -> tuple[str, list[list[InlineKeyboardButton]]]:
    data = reservation_payload(screen.reservation)
    lines = [
        f"سرویس: <code>{html.escape(screen.service_name)}</code>",
        f"پلن رزروشده: <b>{html.escape(data['plan_name'])}</b>",
        f"مبلغ پرداخت‌شده: <b>{format_toman(data['amount'])}</b>",
        f"وضعیت: {html.escape(data['status_label'])}",
    ]
    if data["discount"]:
        lines.insert(3, f"تخفیف: <b>{format_toman(data['discount'])}</b> با کد <code>{html.escape(data['discount_code'])}</code>")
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
    categories = await shop_category_map(session)
    if len(used) <= 1:
        return body, [*(_plan_button(sid, c, ui, categories) for c in screen.choices), _back(sid, ui)]
    rows = []
    for category_id in used:
        category = categories.get(category_id) if category_id is not None else None
        label = kb._category_button_label(category) if category is not None else UNCATEGORIZED_LABEL
        code = UNCATEGORIZED if category_id is None else str(category_id)
        rows.append([InlineKeyboardButton(
            text=label, callback_data=f"svc:rsvc:{sid}:{code}", style=resolve_category_button_style(ui, category)
        )])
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
    categories = await shop_category_map(session)
    rows = [*(_plan_button(service_id, c, ui, categories) for c in plans), _back(service_id, ui, f"svc:rsv:{service_id}")]
    await _edit(callback, EXPLAIN.format(name=html.escape(screen.service_name)), rows)


async def _confirm_view(
    session: AsyncSession, db_user: BotUser, service_name: str, service_id: int, choice: ReservationChoice, ui: dict,
    *, quote: ReservationQuote | None = None,
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    """The last step before paying; its button carries the amount shown, so a change is refused."""
    balance = await get_wallet_balance(session, db_user, shop_id=current_shop_reseller_id())
    total = quote.total if quote else choice.price
    lines = [f"سرویس: <code>{html.escape(service_name)}</code>", f"پلن: <b>{html.escape(choice.name)}</b>"]
    if quote:
        lines.append(f"قیمت: {format_toman(choice.price)}")
        lines.append(f"تخفیف: <b>{format_toman(quote.discount)}</b> با کد <code>{html.escape(quote.code)}</code>")
    lines += [
        f"مبلغ: <b>{format_toman(total)}</b> (همین حالا از کیف پول)",
        f"موجودی کیف پول: <b>{format_toman(max(0, balance))}</b>",
        "با تمام شدن حجم یا زمان سرویس، این پلن یک بار خودکار فعال می‌شود.",
    ]
    if choice.other_category:
        lines.append(f"⚠️ {OTHER_CATEGORY_WARNING}")
    plan_id = choice.plan_id
    rows = [[InlineKeyboardButton(text="✅ پرداخت و رزرو", callback_data=f"svc:rsvok:{service_id}:{plan_id}:{total}")]]
    if quote:
        rows.append([InlineKeyboardButton(text="✖️ برداشتن کد تخفیف", callback_data=f"svc:rsvq:{service_id}:{plan_id}")])
    elif choice.price > 0 and codes_offered(ui):
        rows.append([InlineKeyboardButton(text="🏷 کد تخفیف", callback_data=f"svc:rsvd:{service_id}:{plan_id}")])
    rows.append(_back(service_id, ui, f"svc:rsv:{service_id}"))
    return "\n".join(lines), rows


@router.callback_query(F.data.regexp(r"^svc:rsvq:\d{1,10}:\d{1,10}$"))
async def reservation_confirm(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    try:
        service_id, plan_id = _ids(callback.data, 2)
        screen, ui = await _load_screen(session, db_user, service_id)
        choice = next((c for c in screen.choices if c.plan_id == plan_id), None)
        if screen.reservation is not None or choice is None:
            raise ValueError(screen.blocked_reason or "این پلن برای رزرو در دسترس نیست")
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    # Opening the plan again starts without a code, and leaves an open code prompt.
    await state.set_state(None)
    await state.update_data({CODE_KEY: None})
    await _edit(callback, *await _confirm_view(session, db_user, screen.service_name, service_id, choice, ui))


@router.callback_query(F.data.regexp(r"^svc:rsvd:\d{1,10}:\d{1,10}$"))
async def reservation_ask_code(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext
) -> None:
    service_id, plan_id = _ids(callback.data, 2)
    if not codes_offered(await get_all_settings(session)):
        await callback.answer("کد تخفیف غیرفعال است", show_alert=True)
        return
    await callback.answer()
    coupons = (await list_available_discounts(session, db_user.id, shop_id=current_shop_reseller_id()))[:COUPON_BUTTONS]
    rows = [
        [InlineKeyboardButton(text=f"🏷 {c.percent}٪ — {c.code}", callback_data=f"svc:rsvl:{service_id}:{plan_id}:{c.id}")]
        for c in coupons
    ]
    await state.update_data({TARGET_KEY: [service_id, plan_id]})
    await ask_text(
        callback, state, prompt=CODE_PROMPT_COUPONS if rows else CODE_PROMPT, cancel_code=CODE_CANCEL,
        fsm_state=ReservationInput.code, edit=True, return_to=f"svc:rsvq:{service_id}:{plan_id}",
        extra_inline=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
    )


async def _apply_code(
    session: AsyncSession, db_user: BotUser, state: FSMContext, service_id: int, plan_id: int, code: str
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    """The confirm step with ``code`` on it; ValueError says why it does not apply."""
    ui = await get_all_settings(session)
    quote = await quote_with_code(session, db_user, service_id, plan_id, ui=ui, code=code)
    await state.set_state(None)
    await state.update_data({CODE_KEY: [service_id, plan_id, quote.code]})
    screen = await reservation_screen(session, db_user, service_id, ui=ui)
    return await _confirm_view(session, db_user, screen.service_name, service_id, quote.choice, ui, quote=quote)


@router.callback_query(F.data.regexp(r"^svc:rsvl:\d{1,10}:\d{1,10}:\d{1,10}$"))
async def reservation_coupon(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    service_id, plan_id, coupon_id = _ids(callback.data, 3)
    coupons = await list_available_discounts(session, db_user.id, shop_id=current_shop_reseller_id())
    coupon = next((c for c in coupons if int(c.id) == coupon_id), None)
    try:
        if coupon is None:
            raise ValueError("این تخفیف دیگر قابل استفاده نیست")
        view = await _apply_code(session, db_user, state, service_id, plan_id, coupon.code)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("تخفیف اعمال شد")
    await _edit(callback, *view)


@router.message(ReservationInput.code, F.text)
async def reservation_code(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    target = (await state.get_data()).get(TARGET_KEY)
    if not target:
        await state.set_state(None)
        await message.answer(feedback.INVALID)
        return
    service_id, plan_id = target
    try:
        body, rows = await _apply_code(session, db_user, state, service_id, plan_id, message.text or "")
    except ValueError as exc:
        # The prompt stays open for another code; its cancel returns to the plan.
        await message.answer(
            f"⚠️ {html.escape(user_safe_error(exc))}\nکد دیگری بفرستید یا بازگردید.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[_back(service_id, await get_all_settings(session), f"svc:rsvq:{service_id}:{plan_id}")]
            ),
        )
        return
    await message.answer(format_message(TITLE, body), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def _reopen_after_cancel(message: Message, _state: FSMContext, **_kwargs: object) -> None:
    await message.answer(feedback.CANCELLED)


register_cancel_code(CODE_CANCEL, CancelEntry(reopen=_reopen_after_cancel))


@router.callback_query(F.data.regexp(r"^svc:rsvok:\d{1,10}:\d{1,10}:\d{1,10}$"))
async def reservation_pay(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    try:
        service_id, plan_id, price = _ids(callback.data, 3)
        ui = await get_all_settings(session)
        held = (await state.get_data()).get(CODE_KEY) or [None, None, None]
        # The code belongs to one service and plan; the amount on the button must match it either way.
        code = held[2] if held[:2] == [service_id, plan_id] else None
        await create_reservation(session, db_user, service_id, plan_id, ui=ui, expected_price=price, code=code)
        await state.update_data({CODE_KEY: None})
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
