"""«🔄 بررسی دوباره» on the staff notice of a card gateway payment that waits for the gateway's own review.

Needs ``payments``; the shop comes from the bot the update arrived on and the service looks the payment up inside it.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.feature_staff import resolve_feature_staff
from app.bot.settlement_recheck_entries import RECHECK_PREFIX
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.settlement_recheck import RECHECK_PERMISSION, RecheckOutcome, recheck_settlement
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.user_errors import domain_error_text

router = Router(name="settlement_recheck_bot")

OUTCOME_TEXT = {
    RecheckOutcome.SETTLED: "✅ درگاه پرداخت را تأیید کرد و سفارش اعمال شد.",
    RecheckOutcome.WAITING: "⏳ درگاه هنوز نتیجهٔ نهایی نداده است. ربات خودش هم بررسی را ادامه می‌دهد.",
    RecheckOutcome.CLOSED: "این پرداخت بسته شده و خودکار اعمال نمی‌شود. وضعیت آن را در پنل درگاه ببینید.",
}


@router.callback_query(F.data.regexp(rf"^{RECHECK_PREFIX}\d{{1,10}}$"))
async def recheck(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await resolve_feature_staff(
        session, db_user, RECHECK_PERMISSION, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    try:
        if not staff:
            raise PermissionError
        shop_id = resolve_shop_scope_id(staff)
    except (PermissionError, ShopScopeError):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    # Answered before the gateway call, so Telegram does not expire the tap.
    await callback.answer("در حال بررسی…")
    try:
        text = OUTCOME_TEXT[await recheck_settlement(
            session, settlement_id=int(callback.data.removeprefix(RECHECK_PREFIX)), shop_id=shop_id
        )]
    except ValueError as exc:
        text = domain_error_text(exc)
    if callback.message:
        await callback.message.reply(text)
