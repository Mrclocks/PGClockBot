"""CardPay in the bot: pay an order, top up the wallet, and «بررسی پرداخت».

Handlers only parse the tap, check the customer and shop, and call ``cardpay_settlement``.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import cardpay_checkout_view as view
from app.bot import keyboards as kb
from app.bot import menu_nav as nav
from app.bot.chat_cleanup import keep_message
from app.bot.handlers.psp_check import OUTCOME_TEXT
from app.bot.nav_input import cancel_keyboard
from app.bot.tg_utils import safe_edit_text
from app.config import get_settings
from app.db.models import BotUser, Order, PaymentMethod
from app.services.cardpay_settlement import (
    CUSTOMER_UNAVAILABLE,
    ENABLED_KEY,
    CardPayCheckout,
    CardPayNotReady,
    check_cardpay_payment,
    ensure_gateway_ready,
    reusable_cardpay_topup,
    start_cardpay_checkout,
)
from app.services.chat_records import keep_sent
from app.services.orders import create_wallet_topup, is_customer_order_in_current_shop, start_method_payment
from app.services.payment_settlement import PspCheckOutcome, claim_psp_check_slot
from app.services.redact import user_safe_error
from app.services.users import current_shop_reseller_id, get_all_settings, on

logger = logging.getLogger(__name__)

router = Router(name="cardpay_pay")

_CLOSING_OUTCOMES = frozenset({PspCheckOutcome.SETTLED, PspCheckOutcome.REVIEW, PspCheckOutcome.CLOSED})


async def _show_checkout(
    callback: CallbackQuery,
    ui: dict,
    checkout: CardPayCheckout,
    *,
    amount_toman: int,
    order_id: int,
    payment_id: int,
    extra_rows: list[list[InlineKeyboardButton]],
) -> None:
    if callback.message is None:
        return
    text = view.checkout_text(
        ui,
        checkout,
        amount_toman=amount_toman,
        currency=get_settings().currency,
        order_id=order_id,
        payment_id=payment_id,
    )
    rows = [*view.checkout_rows(checkout), *extra_rows]
    await safe_edit_text(callback.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    # The link and the exact amount must stay while the person pays elsewhere.
    keep_message(callback.message)


@router.callback_query(F.data.regexp(r"^pay:cardpay:\d+$"))
async def pay_cardpay_cb(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
) -> None:
    """CardPay for an order: the payment link and the exact Rial amount; no receipt photo."""
    ui = await get_all_settings(session)
    if not on(ui.get(ENABLED_KEY)):
        await callback.answer("این روش پرداخت غیرفعال است", show_alert=True)
        return
    order = await session.get(Order, int((callback.data or "").rsplit(":", 1)[-1]))
    if not is_customer_order_in_current_shop(order, db_user.id):
        await callback.answer("این سفارش دیگر در دسترس نیست", show_alert=True)
        return
    try:
        await ensure_gateway_ready(session, current_shop_reseller_id())
        payment = await start_method_payment(session, order, db_user.id, PaymentMethod.CARDPAY.value)
        checkout = await start_cardpay_checkout(session, payment, description=f"سفارش #{order.id}")
    except CardPayNotReady as exc:
        logger.warning("cardpay checkout refused: %s", exc)
        await callback.answer(CUSTOMER_UNAVAILABLE, show_alert=True)
        return
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    await _show_checkout(
        callback,
        ui,
        checkout,
        amount_toman=int(order.amount),
        order_id=int(order.id),
        payment_id=int(payment.id),
        extra_rows=cancel_keyboard("pay_wait").inline_keyboard,
    )
    if state is not None:
        await state.update_data(**{nav.NAV_LEVEL: nav.NAV_MAIN})


async def show_cardpay_topup(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: BotUser,
    ui: dict,
    *,
    amount: int,
    method: str,
) -> None:
    """Wallet top-up through CardPay; an unused top-up of the same amount is reused."""
    shop_id = current_shop_reseller_id()
    try:
        await ensure_gateway_ready(session, shop_id)
        payment = await reusable_cardpay_topup(
            session, int(db_user.id), amount, shop_id=shop_id
        ) or await create_wallet_topup(session, db_user.id, amount, method=method)
        checkout = await start_cardpay_checkout(session, payment, description=f"شارژ کیف پول #{payment.id}")
    except CardPayNotReady as exc:
        logger.warning("cardpay top-up refused: %s", exc)
        await callback.answer(CUSTOMER_UNAVAILABLE, show_alert=True)
        return
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await _show_checkout(
        callback,
        ui,
        checkout,
        amount_toman=amount,
        order_id=0,
        payment_id=int(payment.id),
        extra_rows=[[kb.back_button(ui, "wallet:home")]],
    )


@router.callback_query(F.data.regexp(rf"^{view.CHECK_PREFIX}\d+$"))
async def cardpay_check_cb(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    """The payer re-reads their own payment now instead of waiting for the poller."""
    settlement_id = int((callback.data or "").removeprefix(view.CHECK_PREFIX))
    if not claim_psp_check_slot(settlement_id):
        await callback.answer("چند ثانیه بعد دوباره بزنید")
        return
    # Answer before the gateway call so Telegram does not expire the tap.
    await callback.answer("در حال بررسی پرداخت…")
    try:
        outcome = await check_cardpay_payment(
            session, settlement_id=settlement_id, user_id=int(db_user.id), shop_id=current_shop_reseller_id()
        )
    except ValueError as exc:
        if callback.message:
            await callback.message.answer(user_safe_error(exc))
        return
    if callback.message is None:
        return
    if outcome in _CLOSING_OUTCOMES:
        # The payment and cancel buttons no longer apply to this payment.
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            logger.debug("cardpay check: checkout buttons already gone", exc_info=True)
    with keep_sent():  # the payment outcome stays with the checkout it belongs to
        await callback.message.answer(OUTCOME_TEXT[outcome])
