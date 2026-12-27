"""What its own end and the state of its representative mean for a sub-representative.

New sales of a sub-representative stop as soon as its own time ended, its parent expired, was turned
off or ran out of PAYG credit, or when it has no share of its own. Its customers are cut later: with
the parent's own hold or PAYG suspension at once, and ``GRACE`` after its own end or the end of the
parent's subscription. Everything is derived from the records, so nothing here needs to be undone when
the parent renews or gives it more time.

None of it reaches a sub-representative from before shares existed; it keeps selling as it did.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import Select, and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import AccountHold, OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services.account_hold_guard import OPEN_STATUSES
from app.services.billing import is_payg
from app.services.org_principals import DEPTH_TWO, STATUS_ACTIVE
from app.services.representative_shares import total_of

GRACE = timedelta(days=3)

NO_SHARE = "برای این زیرمجموعه حجمی تعیین نشده است؛ تا تعیین حجم، فروش جدید ممکن نیست"
CHILD_OFF = "این زیرمجموعه غیرفعال است و فروش جدید ندارد"
CHILD_ENDED = "زمان این زیرمجموعه تمام شده است؛ تا نمایندهٔ بالادست زمان ندهد، فروش جدید ندارد"
PARENT_STOPPED = "نمایندهٔ بالادست غیرفعال است یا اشتراکش تمام شده؛ تا فعال‌شدن آن فروش جدید ممکن نیست"


@dataclass(frozen=True, slots=True)
class ChildState:
    """One sub-representative as its parent's state leaves it."""

    child_shop_id: int
    child_on: bool
    billed_per_use: bool
    has_share: bool
    parent_on: bool
    # From this moment the customers of the sub-representative are cut too; None: not at all.
    cut_from: datetime | None
    # False for one made before shares existed: the state of its parent does not touch it.
    in_family: bool = True
    # Its own end, when the parent or the owner gave it one, and whether that has passed.
    own_end: datetime | None = None
    own_ended: bool = False

    def sale_refusal(self) -> str | None:
        """Why this shop may not sell new volume now (for staff), or None."""
        if not self.in_family:
            return None
        if not self.child_on:
            return CHILD_OFF
        if self.own_ended:
            return CHILD_ENDED
        if not self.parent_on:
            return PARENT_STOPPED
        return None if self.has_share or self.billed_per_use else NO_SHARE

    def cut_now(self, now: datetime) -> bool:
        return self.in_family and self.cut_from is not None and self.cut_from <= now


def _aware(moment: datetime | None) -> datetime | None:
    return moment.replace(tzinfo=timezone.utc) if moment is not None and moment.tzinfo is None else moment


def _ended_at(profile: ResellerProfile | None, sub: PgAdminSubscription | None, now: datetime) -> datetime | None:
    """When this subscription ended; None while it runs (a PAYG representative has no period)."""
    if sub is None or (profile is not None and is_payg(profile)):
        return None
    expires = _aware(sub.expires_at)
    if sub.access_status != "active":
        return expires or _aware(sub.expired_at) or now
    return expires if expires is not None and expires <= now else None


def child_state(row: Any, now: datetime) -> ChildState:
    child, child_principal, child_sub, parent_principal, parent, parent_sub, parent_hold_id = row
    ended, own_ended = _ended_at(parent, parent_sub, now), _ended_at(child, child_sub, now)
    cuts = [moment + GRACE for moment in (ended, own_ended) if moment is not None]
    held = parent_hold_id is not None or (parent is not None and parent.billing_suspended_at is not None)
    return ChildState(
        child_shop_id=int(child.user_id),
        child_on=str(child_principal.status) == STATUS_ACTIVE,
        billed_per_use=is_payg(child),
        has_share=total_of(child_sub).gb > 0,
        parent_on=(
            str(parent_principal.status) == STATUS_ACTIVE and ended is None and not held
            and (parent is None or bool(parent.is_active))
        ),
        cut_from=now if held else min(cuts, default=None),
        in_family=bool(child.shares_parent_package),
        own_end=_aware(child_sub.expires_at) if child_sub is not None and not is_payg(child) else None,
        own_ended=own_ended is not None,
    )


def children_query() -> tuple[Select[Any], Any]:
    """Rows for ``child_state`` and the child's principal id column to filter and page by."""
    child, parent = aliased(ResellerProfile), aliased(ResellerProfile)
    child_principal, parent_principal = aliased(OrgPrincipal), aliased(OrgPrincipal)
    child_sub, parent_sub = aliased(PgAdminSubscription), aliased(PgAdminSubscription)
    query = (
        select(child, child_principal, child_sub, parent_principal, parent, parent_sub, AccountHold.id)
        .select_from(child_principal)
        .join(child, child.id == child_principal.reseller_profile_id)
        .join(parent_principal, parent_principal.id == child_principal.parent_id)
        .outerjoin(parent, parent.id == parent_principal.reseller_profile_id)
        .outerjoin(child_sub, child_sub.pg_username == child.pg_admin_username)
        .outerjoin(parent_sub, parent_sub.pg_username == parent.pg_admin_username)
        .outerjoin(AccountHold, and_(
            AccountHold.kind == "shop", AccountHold.target_user_id == parent.user_id,
            AccountHold.status.in_(OPEN_STATUSES),
        ))
        .where(child_principal.depth == DEPTH_TWO)
    )
    return query, child


async def subscription_stopped(session: AsyncSession, profile: ResellerProfile) -> bool:
    """Whether this representative's own subscription ended, or its PAYG credit ran out."""
    sub = await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == profile.pg_admin_username)
    )
    return profile.billing_suspended_at is not None or not profile.is_active or (
        _ended_at(profile, sub, datetime.now(timezone.utc)) is not None
    )


async def sale_refusal(session: AsyncSession, shop_id: int) -> str | None:
    """Why this shop may not commit new volume now; None for every shop that is not a sub-representative."""
    query, child = children_query()
    row = (await session.execute(query.where(child.user_id == int(shop_id)).limit(1))).first()
    return child_state(row, datetime.now(timezone.utc)).sale_refusal() if row is not None else None
