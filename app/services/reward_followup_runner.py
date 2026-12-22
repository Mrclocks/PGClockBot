"""Finish the reward steps that ``reward_followups`` still lists."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RewardFollowup
from app.services.cashback_topup import grant_after_topup, reverse_after_topup_void
from app.services.db_safe import rollback_quiet
from app.services.orders import replay_delivery_rewards
from app.services.payment_voids import reverse_voided_order_rewards, topup_void_reason
from app.services.reward_followups import FollowupKind, claim_followup, close_followup, due_followups
from app.services.service_cancellations import reverse_cancelled_service_rewards

logger = logging.getLogger(__name__)


async def _reverse_topup(session: AsyncSession, row: RewardFollowup) -> bool:
    return await reverse_after_topup_void(session, row.target_id, reason=topup_void_reason(row.target_id))


# Each returns True only when every step of the event succeeded.
_RUNNERS: dict[str, Callable[[AsyncSession, RewardFollowup], Awaitable[bool]]] = {
    FollowupKind.DELIVERY: lambda session, row: replay_delivery_rewards(session, row.target_id),
    FollowupKind.ORDER_VOID: lambda session, row: reverse_voided_order_rewards(session, row.target_id),
    FollowupKind.CANCELLATION: lambda session, row: reverse_cancelled_service_rewards(
        session, row.target_id, refunded=row.refunded
    ),
    FollowupKind.TOPUP: lambda session, row: grant_after_topup(session, row.target_id),
    FollowupKind.TOPUP_VOID: _reverse_topup,
}


async def _run_one(session: AsyncSession, followup_id: int, now: datetime) -> bool:
    row = await claim_followup(session, followup_id, now=now)
    if row is None:
        return False
    kind, target_id = FollowupKind(row.kind), int(row.target_id)
    if not await _RUNNERS[kind](session, row):
        return False
    await close_followup(session, kind, target_id)
    return True


async def run_due_followups(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Repeat the due events; returns how many are now complete. One bad row never stops the batch."""
    now = now or datetime.now(timezone.utc)
    finished = 0
    for followup_id in await due_followups(session, now=now):
        try:
            finished += int(await _run_one(session, followup_id, now))
        except Exception:  # noqa: BLE001 - per-row isolation in a background job; the row is retried later
            logger.warning("reward follow-up failed id=%s", followup_id, exc_info=True)
            await rollback_quiet(session)
    return finished
