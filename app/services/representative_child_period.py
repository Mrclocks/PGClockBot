"""The own end of a sub-representative: its parent sets it, and both are told when it passes.

An end only closes what ``representative_parent_state`` derives from it: new sales at once, the customers
``GRACE`` later. More time, or no own end at all, therefore undoes everything by itself. Without an own
end a sub-representative works for as long as its parent's package does.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription
from app.services.db_safe import rollback_quiet
from app.services.representative_cascade import settle_child
from app.services.representative_share_changes import Family
from app.services.representative_shares import ShareError, family_admins, parent_admin_of
from app.services.shop_ended import STATUS_ACTIVE, STATUS_EXPIRED
from app.services.users_ops import days_until

logger = logging.getLogger(__name__)

MAX_DAYS = 3650
ENDED_BATCH = 100
DAYS_INVALID = "زمان زیرمجموعه باید بین ۱ تا ۳۶۵۰ روز باشد"
NO_SHARE_YET = "اول برای این زیرمجموعه حجم تعیین کنید، بعد زمان بدهید"


def checked_days(days: object) -> int | None:
    """None is «no end of its own»."""
    if days is None:
        return None
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise ShareError(DAYS_INVALID)
    return days


async def set_child_end(session: AsyncSession, family: Family, days: object) -> datetime | None:
    """End the sub-representative ``days`` from now, or let it follow its parent (None). Commits.

    Saving the number of days it already has left changes nothing, so a repeated form does not move the end.
    """
    wanted, now = checked_days(days), datetime.now(timezone.utc)
    shares = await parent_admin_of(session, family.child_admin) is not None
    sub = await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == family.child_admin)
        .with_for_update().execution_options(populate_existing=True)
    )
    if sub is None or not shares:
        await rollback_quiet(session)
        raise ShareError(NO_SHARE_YET)
    if wanted is None or days_until(sub.expires_at, now=now) != wanted:
        sub.expires_at = now + timedelta(days=wanted) if wanted is not None else None
    was_cut, ends_at = forget_end(sub), sub.expires_at
    await session.commit()
    await reopen_child(session, sub, family.child_shop_id, was_cut=was_cut)
    return ends_at


def forget_end(sub: PgAdminSubscription) -> bool:
    """Undo what the passed end left on the row; True when ``reopen_child`` must also open the panel again.

    One that ended before its end was derived had its panel access cut by the subscription itself.
    """
    sub.warn_sent_at = sub.expired_at = None
    was_cut = sub.access_status == STATUS_EXPIRED
    if was_cut:
        sub.access_status, sub.access_pending = STATUS_ACTIVE, True
    return was_cut


async def reopen_child(session: AsyncSession, sub: PgAdminSubscription, child_shop_id: int, *, was_cut: bool) -> None:
    """After the new end is committed: bring the shop and, when it was cut, its panel access back."""
    if was_cut:
        # Deferred: the subscription service imports the family modules.
        from app.services.pg_admin_subscription import restore_subscription_access

        await restore_subscription_access(session, sub, commit=True)
    await settle_child(session, child_shop_id)


async def _claim_end(session: AsyncSession, sub_id: int, now: datetime) -> bool:
    claimed = await session.execute(
        update(PgAdminSubscription)
        .where(
            PgAdminSubscription.id == int(sub_id), PgAdminSubscription.expired_at.is_(None),
            PgAdminSubscription.expires_at <= now,
        )
        .values(expired_at=now).execution_options(synchronize_session=False)
    )
    await session.commit()
    return claimed.rowcount == 1


async def tell_ended_children(session_factory: Callable[[], Any]) -> int:
    """Scheduler pass: tell a sub-representative and its parent once that its own time ended."""
    from app.services.subscription_notices import notify_subscription_ended  # aiogram stack, only when due

    now, told = datetime.now(timezone.utc), 0
    async with session_factory() as session:
        due = (await session.scalars(
            select(PgAdminSubscription.id)
            .where(
                PgAdminSubscription.access_status == STATUS_ACTIVE, PgAdminSubscription.expires_at <= now,
                PgAdminSubscription.expired_at.is_(None), PgAdminSubscription.pg_username.in_(family_admins()),
            )
            .order_by(PgAdminSubscription.id).limit(ENDED_BATCH)
        )).all()
    for sub_id in due:
        async with session_factory() as session:
            try:
                if await _claim_end(session, int(sub_id), now):
                    told += 1
                    await notify_subscription_ended(session, await session.get(PgAdminSubscription, int(sub_id)))
            except Exception:
                logger.warning("ended notice of sub-representative subscription=%s failed", sub_id, exc_info=True)
    return told
