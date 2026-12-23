"""A receipt sent as text outside any step, for example the bank's SMS pasted after the card number was shown.

Registered after every other text handler, and it answers only a customer whose card transfer waits for its receipt.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import BaseFilter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.receipt_input import handle_receipt
from app.db.models import BotUser, Payment
from app.services.receipt_intake import payment_awaiting_receipt, wants_words
from app.services.users import current_shop_reseller_id

router = Router(name="receipt_text_bot")


class WaitingCardPayment(BaseFilter):
    """Gives the handler the payment this text belongs to; no match without one."""

    async def __call__(self, message: Message, session: AsyncSession, db_user: BotUser) -> bool | dict[str, Payment]:
        payment = await payment_awaiting_receipt(session, int(db_user.id), current_shop_reseller_id(), for_text=True)
        if payment is None or not await wants_words(session, payment, message.text or ""):
            return False
        return {"payment": payment}


@router.message(
    F.text, ~F.text.startswith("/"), F.chat.type == ChatType.PRIVATE, StateFilter(None), WaitingCardPayment()
)
async def receipt_text(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, payment: Payment,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    await handle_receipt(
        message, session, db_user, state, payment, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
