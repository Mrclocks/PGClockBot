"""Which rate applies to which part of a PAYG shop's traffic.

A shop's traffic is billed some minutes after it was used, or much later while its wallet is
empty. Every change of what a gigabyte costs therefore leaves a mark at the traffic counter
where it was first seen, and usage before the mark keeps the earlier rate. A mark at rate 0
starts traffic that is not billed here (paid when it is given to a user, or not at all).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile, UsageRateMark

GB = 1024**3


@dataclass(frozen=True, slots=True)
class UsageSegment:
    """Traffic between two counter values that is billed at one rate."""

    start: int
    end: int
    rate_per_gb: int

    @property
    def cost(self) -> int:
        return (self.end - self.start) * self.rate_per_gb // GB


def segments_between(marks: Sequence[UsageRateMark], start: int, end: int) -> list[UsageSegment]:
    """Split ``start..end`` at the marks (oldest first); traffic before the first mark has its rate."""
    segments: list[UsageSegment] = []
    for index, mark in enumerate(marks):
        since = start if index == 0 else max(start, int(mark.from_bytes))
        until = min(end, int(marks[index + 1].from_bytes)) if index + 1 < len(marks) else end
        if until > since:
            segments.append(UsageSegment(since, until, int(mark.rate_per_gb)))
    return segments


async def rate_marks(session: AsyncSession, reseller_user_id: int) -> list[UsageRateMark]:
    rows = await session.scalars(
        select(UsageRateMark).where(UsageRateMark.reseller_user_id == int(reseller_user_id))
        .order_by(UsageRateMark.from_bytes, UsageRateMark.id)
    )
    return list(rows)


async def note_rate(session: AsyncSession, profile: ResellerProfile, *, used: int, rate: int) -> list[UsageRateMark]:
    """Record that ``rate`` applies from the counter value ``used`` on, and return the shop's marks.

    Does not commit. A shop without marks starts at its watermark. The row lock makes two
    billing runs that see the same change write it once.
    """
    shop_id = int(profile.user_id)
    marks = await rate_marks(session, shop_id)
    if marks and int(marks[-1].rate_per_gb) == rate:
        return marks
    await session.execute(select(ResellerProfile.id).where(ResellerProfile.user_id == shop_id).with_for_update())
    marks = await rate_marks(session, shop_id)
    if marks and int(marks[-1].rate_per_gb) == rate:
        return marks
    if marks and int(marks[-1].from_bytes) >= used:
        # Nothing was used under the previous rate.
        marks[-1].rate_per_gb = rate
    else:
        start = used if marks else int(profile.billing_watermark_bytes or 0)
        mark = UsageRateMark(reseller_user_id=shop_id, from_bytes=start, rate_per_gb=rate)
        session.add(mark)
        marks.append(mark)
    await session.flush()
    return marks


async def forget_paid_marks(session: AsyncSession, marks: Sequence[UsageRateMark], *, watermark: int) -> None:
    """Drop the rates whose traffic is billed; the one in force stays. Does not commit."""
    paid = [int(mark.id) for mark, after in zip(marks, marks[1:], strict=False) if int(after.from_bytes) <= watermark]
    if paid:
        await session.execute(delete(UsageRateMark).where(UsageRateMark.id.in_(paid)))


async def restart_usage_rates(session: AsyncSession, reseller_user_id: int) -> None:
    """Forget every rate: the traffic counter or the billing itself starts again. Does not commit."""
    await session.execute(delete(UsageRateMark).where(UsageRateMark.reseller_user_id == int(reseller_user_id)))


async def shift_usage_rates(session: AsyncSession, reseller_user_id: int, *, above: int, by: int) -> None:
    """Move the marks of unbilled traffic along with a watermark that jumps over ``by`` foreign bytes."""
    await session.execute(
        update(UsageRateMark)
        .where(UsageRateMark.reseller_user_id == int(reseller_user_id), UsageRateMark.from_bytes > int(above))
        .values(from_bytes=UsageRateMark.from_bytes + int(by))
        .execution_options(synchronize_session=False)
    )
