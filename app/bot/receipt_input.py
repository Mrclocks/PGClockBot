"""One receipt message of a customer in the bots: a photo, a text, or a photo with a caption."""

from __future__ import annotations

from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.chat_cleanup import keep_message
from app.bot.menu_nav import acknowledge_receipt, clear_checkout_nav
from app.bot.nav_input import retire_prompt_buttons
from app.db.models import BotUser, Order, Payment
from app.services.chat_records import keep_sent
from app.services.receipt_intake import ReceiptPhoto, take_receipt


async def handle_receipt(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, payment: Payment, *,
    is_reseller_bot: bool, reseller_owner_id: int | None,
) -> None:
    """Hand the message to its payment and tell the customer what happened or what is still missing."""
    photo = message.photo[-1] if message.photo else None
    keep_message(message)  # the buyer's receipt stays with the payment it belongs to
    step = await state.get_state()
    answer = await take_receipt(
        session, payment, bot=message.bot, user_tg_id=message.from_user.id if message.from_user else None,
        photo=ReceiptPhoto(photo.file_id, photo.file_unique_id) if photo else None,
        text=message.caption if photo else message.text,
    )
    if not answer.is_complete:
        # The step and its «انصراف» stay, so the missing part can simply be sent.
        with keep_sent():
            await message.answer(answer.text or "")
        return
    await retire_prompt_buttons(message, state)
    if step is not None and await state.get_state() == step:
        await state.clear()
    if not answer.text:
        await clear_checkout_nav(state)
        return
    # Receipt ack only: the welcome screen is not sent again under it.
    await acknowledge_receipt(
        message, session, db_user, text=answer.text, state=state, is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        order=await session.get(Order, payment.order_id) if payment.order_id else None,
    )
