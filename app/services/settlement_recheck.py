"""Staff ask the card gateway about a payment that waits for a person, without waiting for the poller.

«بزن به کارت» and CardPay leave such a payment open: once the gateway's own review ends, the next read settles
or closes it. The check never approves anything itself; the same verify functions as the poller decide.
"""

from __future__ import annotations

import logging
from enum import Enum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PaymentSettlement, SettlementStatus
from app.services.bbc_settlement import CHANNEL_BBC, deliver_once, verify_bbc_settlement
from app.services.cardpay_settlement import CHANNEL_CARDPAY, verify_cardpay_settlement
from app.services.payment_settlement import claim_psp_check_slot, deliver_psp_once

logger = logging.getLogger(__name__)

RECHECK_PERMISSION = "payments"
NOT_FOUND = "این پرداخت پیدا نشد"
TOO_SOON = "همین حالا بررسی شد؛ چند ثانیه بعد دوباره بزنید."
UNREACHABLE = "درگاه پاسخ نداد؛ وضعیت پرداخت تغییری نکرد. چند دقیقه بعد دوباره امتحان کنید."

_CHECKS = {
    CHANNEL_BBC: (verify_bbc_settlement, deliver_once),
    CHANNEL_CARDPAY: (verify_cardpay_settlement, deliver_psp_once),
}
_OPEN = frozenset({SettlementStatus.CREATED.value, SettlementStatus.AWAITING.value, SettlementStatus.SETTLING.value})


class RecheckOutcome(Enum):
    SETTLED = "settled"
    WAITING = "waiting"
    CLOSED = "closed"


async def recheck_settlement(session: AsyncSession, *, settlement_id: int, shop_id: int | None) -> RecheckOutcome:
    """Read one of this shop's payments from its gateway now and say where it stands."""
    scope = (
        PaymentSettlement.shop_owner_id.is_(None) if shop_id is None else PaymentSettlement.shop_owner_id == int(shop_id)
    )
    settlement = await session.scalar(select(PaymentSettlement).where(PaymentSettlement.id == int(settlement_id), scope))
    if settlement is None or settlement.channel not in _CHECKS:
        raise ValueError(NOT_FOUND)
    if not claim_psp_check_slot(int(settlement.id)):
        raise ValueError(TOO_SOON)
    verify, deliver = _CHECKS[settlement.channel]
    try:
        await verify(session, settlement)
    except ValueError as exc:  # every gateway error of both providers is one
        logger.info("staff settlement check not verified settlement=%s", settlement_id, exc_info=True)
        raise ValueError(UNREACHABLE) from exc
    if settlement.status == SettlementStatus.SETTLED.value:
        await deliver(session, settlement)
        return RecheckOutcome.SETTLED
    return RecheckOutcome.WAITING if settlement.status in _OPEN else RecheckOutcome.CLOSED
