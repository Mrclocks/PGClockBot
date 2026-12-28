"""Volume a representative did not use before its renewal, and whether its package carries it over.

A renewal empties the admin's own counter, so what was left of its limit is lost unless the package
has «انتقال حجم مانده» on. The carried part is recorded apart from the bought extras: it is never
priced, and the next renewal works it out again instead of adding to it. What the customers may
still use is inside it, so the volume free to sell is the same just before and just after.
Only the representative's own rest is carried; its sub-representatives start their share again.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan
from app.services.billing import GB
from app.services.hand_added import (
    UNREADABLE_CAPACITY,
    LiveLimits,
    PgCapacityUnreadable,
    included_by_plan,
    live_limits_of,
)
from app.services.numbers import to_fa_digits
from app.services.pg_read_cache import uncached_reads
from app.services.renewal_carry import plan_carries_unused
from app.services.representative_shares import Share, limits_are_pending, own_limits, shares_passed_on, total_of

logger = logging.getLogger(__name__)


async def _own_limit_bytes(session: AsyncSession, sub: PgAdminSubscription, live: LiveLimits) -> int:
    """The admin's own limit; the recorded one while the panel lost it or has not confirmed it. 0 is unlimited."""
    if live.volume_bytes > 0 and not await limits_are_pending(session, sub.pg_username):
        return live.volume_bytes
    total = total_of(sub)
    if not int(sub.base_gb or 0):
        total = Share(gb=total.gb + (await included_by_plan(session, sub)).gb)
    return own_limits(total, await shares_passed_on(session, sub.pg_username)).gb * int(GB)


async def unused_gb(session: AsyncSession, sub: PgAdminSubscription | None, live: LiveLimits, used_bytes: int) -> int:
    """Whole gigabytes left of the admin's limit; 0 for an unlimited one, which has nothing to lose."""
    if sub is None:
        return 0
    return max(0, await _own_limit_bytes(session, sub, live) - max(0, int(used_bytes))) // int(GB)


async def read_unused_gb(session: AsyncSession, pg: Any, sub: PgAdminSubscription) -> int:
    """The unused volume right now; ``PgCapacityUnreadable`` when the panel does not say it."""
    try:
        with uncached_reads():
            admin = await pg.get_admin(sub.pg_username)
    except Exception:
        logger.warning("reading the use of admin %s failed", sub.pg_username, exc_info=True)
        raise PgCapacityUnreadable(UNREADABLE_CAPACITY) from None
    used = admin.get("used_traffic") if isinstance(admin, dict) else None
    if not isinstance(used, int | float) or isinstance(used, bool):
        raise PgCapacityUnreadable(UNREADABLE_CAPACITY)
    return await unused_gb(session, sub, live_limits_of(admin), int(used))


def renewal_note(plan: ResellerPlan, *, timed: bool, left_gb: int | None) -> str | None:
    """What the renewal does with the unused volume, for the buyer; ``left_gb`` is None when unknown."""
    if not timed or left_gb == 0:
        return None
    carries = plan_carries_unused(plan)
    if left_gb is None:
        return None if carries else "اگر از حجم این دوره چیزی مانده باشد، به دورهٔ بعد منتقل نمی‌شود."
    if carries:
        return to_fa_digits(f"{left_gb} گیگ حجم مصرف‌نشدهٔ این دوره به دورهٔ بعد منتقل می‌شود.")
    return to_fa_digits(f"{left_gb} گیگ حجم مصرف‌نشدهٔ این دوره منتقل نمی‌شود و با تمدید از بین می‌رود.")
