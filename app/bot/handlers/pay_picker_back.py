"""«بازگشت» from the card, gateway and crypto-wallet choice back to the payment methods.

A customer who opens the list of wallets (or cards, or gateways) of one method and wants another
method returns to the methods of the same order, or of the same wallet top-up amount, instead of
starting the purchase again. Nothing is paid or changed here; the order is checked to be the
customer's own, in this shop, and still waiting for a payment method.
"""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.wallet import WalletStates, present_topup_methods
from app.bot.menu_nav import present_order_pay
from app.config import get_settings
from app.db.models import BotUser, Order, OrderStatus
from app.services.checkout_summary import checkout_summary
from app.services.orders import is_customer_order_in_current_shop

router = Router(name="pay_picker_back")

ORDER_GONE = "این سفارش دیگر در دسترس نیست"
TOPUP_GONE = "ابتدا مبلغ شارژ را وارد کنید"
MIN_TOPUP_AMOUNT = 1000
# orders.id is a 32-bit integer; a larger id in a forged button would fail in the database.
MAX_ORDER_ID = 2**31 - 1


@router.callback_query(F.data.regexp(r"^pay:m:\d{1,10}$"))
async def order_picker_back(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    order_id = int((callback.data or "").removeprefix(kb.PICKER_BACK_PREFIX))
    order = await session.get(Order, order_id) if 1 <= order_id <= MAX_ORDER_ID else None
    if not is_customer_order_in_current_shop(order, db_user.id) or order.status != OrderStatus.PENDING.value:
        await callback.answer(ORDER_GONE, show_alert=True)
        return
    await callback.answer()
    if callback.message is None:
        return
    summary = await checkout_summary(session, order, currency=get_settings().currency)
    await present_order_pay(
        callback.message, session, db_user, int(order.id), state=state, summary=summary,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(F.data == kb.TOPUP_PICKER_BACK, WalletStates.choose_method)
async def topup_picker_back(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    amount = int((await state.get_data()).get("topup_amount") or 0)
    if amount < MIN_TOPUP_AMOUNT:
        await callback.answer(TOPUP_GONE, show_alert=True)
        return
    await callback.answer()
    if callback.message is None:
        return
    await present_topup_methods(
        callback.message, session, db_user, state, amount,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
