"""Rewards still owed, or still to be taken back, after a committed sale, void or cancellation.

The reward steps run right after the money moved, each in its own commit. A failure or a crash between
them used to leave only a log line. ``open_followup`` writes a row in the same transaction as the event;
``close_followup`` removes it once every step succeeded, and ``reward_followup_runner`` repeats the steps
of the rows that stay. Every step is idempotent, so running one twice changes nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RewardFollowup
from app.py_compat import StrEnum

# Long enough for the request that opened the row to finish its own steps.
FIRST_RETRY = timedelta(minutes=5)
MAX_RETRY = timedelta(hours=6)
BATCH = 50


class FollowupKind(StrEnum):
    """What happened; ``target_id`` is the order, the payment or the service of the event."""

    DELIVERY = "delivery"
    ORDER_VOID = "order_void"
    CANCELLATION = "cancellation"
    TOPUP = "topup"
    TOPUP_VOID = "topup_void"


async def open_followup(
    session: AsyncSession, kind: FollowupKind, target_id: int, *, refunded: bool = True
) -> None:
    """Record the event in the caller's transaction; the caller commits."""
    await session.execute(
        insert(RewardFollowup)
        .values(
            kind=str(kind), target_id=int(target_id), refunded=refunded,
            next_at=datetime.now(timezone.utc) + FIRST_RETRY,
        )
        .on_conflict_do_nothing(constraint="uq_reward_followups_target")
    )


async def close_followup(session: AsyncSession, kind: FollowupKind, target_id: int) -> None:
    """Every step of the event succeeded; commits."""
    await session.execute(
        delete(RewardFollowup)
        .where(RewardFollowup.kind == str(kind), RewardFollowup.target_id == int(target_id))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


def retry_delay(attempts: int) -> timedelta:
    """5 minutes, then doubled each time up to six hours."""
    return min(MAX_RETRY, FIRST_RETRY * 2 ** min(max(0, attempts), 10))


async def due_followups(session: AsyncSession, *, now: datetime) -> list[int]:
    return list(await session.scalars(
        select(RewardFollowup.id).where(RewardFollowup.next_at <= now).order_by(RewardFollowup.next_at).limit(BATCH)
    ))


async def claim_followup(session: AsyncSession, followup_id: int, *, now: datetime) -> RewardFollowup | None:
    """Move the row's next run away and commit, so a second worker skips it; ``None`` when it is not due."""
    row = await session.get(RewardFollowup, followup_id, populate_existing=True)
    if row is None:
        return None
    claimed = await session.execute(
        update(RewardFollowup)
        .where(RewardFollowup.id == followup_id, RewardFollowup.next_at <= now)
        .values(attempts=RewardFollowup.attempts + 1, next_at=now + retry_delay(row.attempts + 1))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if claimed.rowcount != 1:
        return None
    return await session.get(RewardFollowup, followup_id, populate_existing=True)
