"""«تغییر پلن» of a service: pick a dearer plan, see the ways and prices, confirm, pay.

The screens only show what ``service_plan_change`` priced. The amount and one key per way are kept in the
chat's state, so a tap buys exactly what it showed and a repeated tap finds the same order.
"""

from __future__ import annotations

import html
import logging
import secrets

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.chat_cleanup import keep_message
from app.bot.menu_nav import present_order_pay
from app.bot.tg_utils import safe_edit_text
from app.config import get_settings
from app.db.models import BotUser, Plan, UserService
from app.services import bot_feedback_texts as feedback
from app.services.plan_change_notes import CHANGE_BUTTON
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_message, format_toman
from app.services.numbers import to_fa_digits
from app.services.orders import get_catalog_plan, pay_with_wallet
from app.services.plan_categories import shop_category_map
from app.services.plan_change_notes import WAY_DIFFERENCE, WAY_FRESH
from app.services.redact import user_safe_error
from app.services.service_plan_change import (
    PRICE_CHANGED,
    ChangeOffer,
    PlanOffers,
    auto_renew_note,
    change_view,
    create_change_order,
)
from app.services.service_scope import customer_may_use_service
from app.services.users import current_shop_reseller_id, get_all_settings, on

logger = logging.getLogger(__name__)
router = Router(name="service_plan_change")

TITLE = CHANGE_BUTTON
STATE_KEY = "plan_change"
LIST_TEXT = "پلن جدید را انتخاب کنید. قیمت‌ها برای تغییر از همین حالا هستند."
NOTHING_LARGER = "پلن بزرگ‌تری برای این سرویس نیست"
WALLET_OFF = "پرداخت با کیف پول در این فروشگاه غیرفعال است"
DONE_TEXT = "پلن سرویس به «{plan}» تغییر کرد."
WAY_CODES = {"d": WAY_DIFFERENCE, "f": WAY_FRESH}
CODE_OF_WAY = {way: code for code, way in WAY_CODES.items()}


def _money(amount: int) -> str:
    return format_toman(int(amount), get_settings().currency)


async def _service(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> UserService | None:
    service = await session.get(UserService, int((callback.data or "").split(":")[2]))
    if not await customer_may_use_service(session, service, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return None
    return service


async def _plans(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, service: UserService
) -> list[PlanOffers] | None:
    """The plans on offer now; an alert and None when there are none."""
    try:
        view = await change_view(session, user_id=int(db_user.id), service=service, shop_id=current_shop_reseller_id())
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return None
    if not view.plans:
        await callback.answer(NOTHING_LARGER, show_alert=True)
        return None
    return view.plans


@router.callback_query(F.data.regexp(r"^svc:pc:\d{1,10}$"))
async def plan_change_list(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    service = await _service(callback, session, db_user)
    if service is None or (plans := await _plans(callback, session, db_user, service)) is None:
        return
    await callback.answer()
    ui = await get_all_settings(session)
    categories = await shop_category_map(session)
    rows = [
        [InlineKeyboardButton(
            text=f"{row.plan.name} — {_money(row.offers[0].amount)}",
            callback_data=f"svc:pcp:{int(service.id)}:{int(row.plan.id)}",
            style=kb.plan_color(ui, row.plan, categories),
        )]
        for row in plans
    ]
    rows.append([kb.back_button(ui, f"svc:renew:{int(service.id)}")])
    if callback.message:
        await safe_edit_text(
            callback.message, format_message(TITLE, LIST_TEXT), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )


def _way_text(offer: ChangeOffer) -> str:
    lines = [f"<b>{offer.title}</b> — {html.escape(_money(offer.amount))}", html.escape(offer.explanation)]
    lines += [html.escape(to_fa_digits(warning)) for warning in offer.warnings]
    lines += [html.escape(to_fa_digits(f"{label}: {value}")) for label, value in offer.rows]
    return "\n".join(lines)


@router.callback_query(F.data.regexp(r"^svc:pcp:\d{1,10}:\d{1,10}$"))
async def plan_change_ways(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext
) -> None:
    service = await _service(callback, session, db_user)
    if service is None or (plans := await _plans(callback, session, db_user, service)) is None:
        return
    plan_id = int((callback.data or "").rsplit(":", 1)[-1])
    chosen = next((row for row in plans if int(row.plan.id) == plan_id), None)
    if chosen is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    await state.update_data(**{STATE_KEY: {
        "service_id": int(service.id), "plan_id": plan_id,
        "ways": {offer.way: {"amount": offer.amount, "key": secrets.token_hex(16)} for offer in chosen.offers},
    }})
    note = await auto_renew_note(session, service, chosen.plan)
    parts = [f"پلن جدید: <b>{html.escape(chosen.plan.name)}</b>", *(_way_text(offer) for offer in chosen.offers)]
    if note:
        parts.append(html.escape(note))
    rows = [
        [InlineKeyboardButton(
            text=f"{offer.title} · {_money(offer.amount)}",
            callback_data=f"svc:pcw:{int(service.id)}:{plan_id}:{CODE_OF_WAY[offer.way]}",
        )]
        for offer in chosen.offers
    ]
    rows.append([kb.back_button(await get_all_settings(session), f"svc:pc:{int(service.id)}")])
    if callback.message:
        await safe_edit_text(
            callback.message, format_message(TITLE, "\n\n".join(parts)),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


async def _shown(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, service: UserService
) -> tuple[Plan, str, dict] | None:
    """The plan, the way and what the last screen showed for them; an alert when that screen is stale."""
    _, _, _, plan_raw, code = (callback.data or "").split(":")
    way = WAY_CODES[code]
    kept = (await state.get_data()).get(STATE_KEY) or {}
    shown = (kept.get("ways") or {}).get(way)
    plan = await get_catalog_plan(session, int(plan_raw))
    if plan is None or shown is None or (kept.get("service_id"), kept.get("plan_id")) != (int(service.id), int(plan.id)):
        await callback.answer(PRICE_CHANGED, show_alert=True)
        return None
    return plan, way, shown


@router.callback_query(F.data.regexp(r"^svc:pcw:\d{1,10}:\d{1,10}:f$"))
async def plan_change_ask(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext
) -> None:
    """A new period is paid from the wallet at once, so it is confirmed first."""
    service = await _service(callback, session, db_user)
    if service is None or (shown := await _shown(callback, session, state, service)) is None:
        return
    plan, _way, offer = shown
    ui = await get_all_settings(session)
    if not on(ui.get("pay_wallet_enabled")):
        await callback.answer(WALLET_OFF, show_alert=True)
        return
    await callback.answer()
    ids = f"{int(service.id)}:{int(plan.id)}"
    text = (
        f"دورهٔ فعلی همین حالا تمام می‌شود و دورهٔ تازه با «{html.escape(plan.name)}» شروع می‌شود.\n"
        f"<b>{html.escape(_money(offer['amount']))}</b> از کیف پول شما کم می‌شود."
    )
    rows = [
        [InlineKeyboardButton(text="✅ تأیید و پرداخت از کیف پول", callback_data=f"svc:pcok:{ids}:f")],
        [kb.back_button(ui, f"svc:pcp:{ids}")],
    ]
    if callback.message:
        await safe_edit_text(
            callback.message, format_message(TITLE, text), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )


@router.callback_query(F.data.regexp(r"^svc:(pcw:\d{1,10}:\d{1,10}:d|pcok:\d{1,10}:\d{1,10}:f)$"))
async def plan_change_order(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    service = await _service(callback, session, db_user)
    if service is None or (shown := await _shown(callback, session, state, service)) is None:
        return
    plan, way, offer = shown
    ui = await get_all_settings(session)
    if way == WAY_DIFFERENCE and not kb.any_checkout_method_enabled(ui):
        await callback.answer(feedback.NO_PAYMENT_METHOD, show_alert=True)
        return
    if way == WAY_FRESH and not on(ui.get("pay_wallet_enabled")):
        await callback.answer(WALLET_OFF, show_alert=True)
        return
    service_id, plan_name = int(service.id), str(plan.name)
    try:
        order = await create_change_order(
            session, user_id=int(db_user.id), service=service, plan=plan, way=way,
            shop_id=current_shop_reseller_id(), agreed_amount=offer["amount"], request_key=offer["key"],
        )
        if way == WAY_FRESH:
            await pay_with_wallet(session, order, db_user)
    except Exception as exc:  # noqa: BLE001 - shown to the customer as a safe message
        logger.warning("plan change failed service=%s", service_id, exc_info=True)
        await rollback_quiet(session)
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    if callback.message is None:
        return
    if way == WAY_FRESH:
        await safe_edit_text(
            callback.message, format_message("✅ پلن تغییر کرد", html.escape(DONE_TEXT.format(plan=plan_name))),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, f"svc:view:{service_id}")]]),
        )
        keep_message(callback.message)
        return
    await present_order_pay(
        callback.message, session, db_user, int(order.id), state=state,
        summary=format_message(
            f"{TITLE} — سفارش #{order.id}",
            f"پلن جدید: <b>{html.escape(plan_name)}</b>\nمبلغ: <b>{html.escape(_money(order.amount))}</b>",
        ),
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
