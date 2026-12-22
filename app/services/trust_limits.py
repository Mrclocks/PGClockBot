"""What a low trust score changes for a customer; everything here is off until the shop turns it on.

With ``ENFORCE_KEY`` a «مشکوک» customer's receipts always wait for a person and only one may wait at a
time, and a «پرریسک» customer cannot start a payment that is proved with a receipt (card, crypto address,
payment link). Gateways and the wallet stay open, so a wrong score never locks anyone out of paying.
With ``AUTO_BLOCK_KEY`` two fake receipts within ``FAKE_WINDOW`` block the customer, which staff undo as any other block.

The customer only reads a neutral text; the score is never mentioned.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, BotUserShop, PaymentMethod, Role
from app.services.customer_trust import FAKES_FOR_RISKY, LEVEL_RISKY, TrustError, lock_trust, trust_customer, trust_of
from app.services.payment_limits import PaymentLimitError
from app.services.shop_membership import ensure_member
from app.services.staff_audit import ACTOR_LABELS, ACTOR_SYSTEM, StaffActor, add_staff_action
from app.services.trust_settings import AUTO_BLOCK_KEY, ENFORCE_KEY
from app.services.users import get_setting, is_protected_admin, on

logger = logging.getLogger(__name__)

RECEIPT_METHODS = frozenset({PaymentMethod.CARD.value, PaymentMethod.CRYPTO.value, PaymentMethod.GATEWAY.value})
METHOD_CLOSED_TEXT = "این روش پرداخت برای شما در دسترس نیست؛ روش دیگری را انتخاب کنید یا به پشتیبانی پیام دهید."
BLOCK_REASON = "مسدودی خودکار: دو رسید جعلی"
LOW_TRUST_REVIEW_LIMIT = 1


async def _enforced(session: AsyncSession, shop_id: int | None) -> bool:
    return on(await get_setting(session, ENFORCE_KEY, "0", reseller_id=shop_id))


async def holds_receipt(session: AsyncSession, shop_id: int | None, user_id: int) -> bool:
    """Whether this customer's receipt must wait for a person."""
    return await _enforced(session, shop_id) and (await trust_of(session, shop_id, user_id)).is_low


async def assert_method_open(session: AsyncSession, shop_id: int | None, user_id: int, method: str) -> None:
    """Refuse to start a receipt payment for a «پرریسک» customer of a shop that asked for it."""
    if method not in RECEIPT_METHODS or not await _enforced(session, shop_id):
        return
    if (await trust_of(session, shop_id, user_id)).level == LEVEL_RISKY:
        raise PaymentLimitError(METHOD_CLOSED_TEXT)


async def block_after_fakes(session: AsyncSession, shop_id: int | None, user_id: int) -> bool:
    """Block a customer whose second fake receipt was just recorded; the caller commits both together.

    A shop's block is for that shop only, the platform's is for the account. Shop owners, admins and a
    shop's own staff are never blocked.
    """
    if not on(await get_setting(session, AUTO_BLOCK_KEY, "0", reseller_id=shop_id)):
        return False
    # Two fakes decided at the same moment would each see only their own.
    await lock_trust(session, user_id)
    if (await trust_of(session, shop_id, user_id)).recent_fakes < FAKES_FOR_RISKY:
        return False
    try:
        customer = await trust_customer(session, shop_id, user_id)
    except TrustError:
        logger.info("automatic block skipped user=%s shop=%s", user_id, shop_id, exc_info=True)
        return False
    is_customer = (customer.role or Role.USER.value) == Role.USER.value and not is_protected_admin(customer)
    if not is_customer or not await _block(session, shop_id, user_id):
        return False
    actor = StaffActor(shop_id=shop_id, kind=ACTOR_SYSTEM, user_id=None, label=ACTOR_LABELS[ACTOR_SYSTEM])
    add_staff_action(
        session, actor, action="customer_block", target_type="customer", target_id=int(user_id), reason=BLOCK_REASON
    )
    return True


async def _block(session: AsyncSession, shop_id: int | None, user_id: int) -> bool:
    if shop_id is None:
        change = update(BotUser).where(BotUser.id == int(user_id), BotUser.is_blocked.is_(False)).values(is_blocked=True)
    else:
        await ensure_member(session, user_id, shop_id)
        change = (
            update(BotUserShop)
            .where(
                BotUserShop.bot_user_id == int(user_id), BotUserShop.shop_id == shop_id,
                BotUserShop.is_blocked.is_(False),
            )
            .values(is_blocked=True, blocked_at=datetime.now(timezone.utc), blocked_reason=BLOCK_REASON)
        )
    return (await session.execute(change.execution_options(synchronize_session=False))).rowcount == 1
