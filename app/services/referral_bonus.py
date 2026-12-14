"""Wallet bonus a referrer earns for an invited customer.

The bonus is paid once per invited customer, into the purse of the shop the referral was
made in, either when the friend joins (``referral_bonus_on_signup``) or after the friend's
first delivered purchase. Both paths share one wallet reason and idempotency key, so the
second path never pays again.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, WalletTransaction
from app.services.db_safe import rollback_and_reload
from app.services.users import get_setting, on
from app.services.wallet import credit_wallet

logger = logging.getLogger(__name__)

REFERRAL_BONUS_KEY = "referral_bonus"
REFERRAL_BONUS_ON_SIGNUP_KEY = "referral_bonus_on_signup"


def referral_bonus_reason(referred_id: int) -> str:
    return f"referral:{int(referred_id)}"


async def _shop_setting(session: AsyncSession, key: str, shop_id: int | None) -> str:
    # 0 pins the platform's setting; None would read the settings of the bot in use.
    return str(await get_setting(session, key, "0", reseller_id=shop_id or 0) or "0")


async def referral_bonus_amount(session: AsyncSession, shop_id: int | None) -> int:
    raw = (await _shop_setting(session, REFERRAL_BONUS_KEY, shop_id)).replace(",", "").strip()
    try:
        return max(int(raw or "0"), 0)
    except ValueError:
        return 0


async def is_signup_bonus_enabled(session: AsyncSession, shop_id: int | None) -> bool:
    return on(await _shop_setting(session, REFERRAL_BONUS_ON_SIGNUP_KEY, shop_id))


async def _already_paid(session: AsyncSession, *, referrer_id: int, reason: str) -> bool:
    paid_id = await session.scalar(
        select(WalletTransaction.id)
        .where(WalletTransaction.user_id == referrer_id, WalletTransaction.reason == reason)
        .limit(1)
    )
    return paid_id is not None


async def pay_referral_bonus(session: AsyncSession, *, referred: BotUser, shop_id: int | None) -> bool:
    """Credit the referrer of ``referred`` once; returns True when this call paid.

    Bonuses paid before the idempotency key existed carry only the reason, so the reason
    is checked first; the unique key closes the race between two concurrent calls.
    """
    if not referred.referred_by_id:
        return False
    bonus = await referral_bonus_amount(session, shop_id)
    if bonus <= 0:
        return False
    referrer_id = int(referred.referred_by_id)
    reason = referral_bonus_reason(int(referred.id))
    if await _already_paid(session, referrer_id=referrer_id, reason=reason):
        return False
    referrer = await session.get(BotUser, referrer_id)
    if referrer is None:
        return False
    await credit_wallet(session, referrer, bonus, reason, shop_id=shop_id, idempotency_key=reason)
    return True


async def pay_signup_referral_bonus(session: AsyncSession, referred: BotUser) -> None:
    """Best effort at registration: pay the bonus now when the shop chose to skip the purchase."""
    shop_id = int(referred.referral_shop_id) if referred.referral_shop_id else None
    referred_id = int(referred.id)
    try:
        if await is_signup_bonus_enabled(session, shop_id):
            await pay_referral_bonus(session, referred=referred, shop_id=shop_id)
    except Exception:  # noqa: BLE001 - optional reward after a committed registration; logged and rolled back
        logger.warning("signup referral bonus failed referred=%s", referred_id, exc_info=True)
        await rollback_and_reload(session, referred)
