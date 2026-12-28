"""Renew a sub-representative with a package of its parent: more time, and the volume of a new period.

The parent's own renewal empties the counters of everybody below it, so after one the volume is there already and
only time is added. Otherwise the package's volume is given on top of what was used, for this period only, out of
the parent's free room. A PAYG parent has no periods: it buys the package's volume on top of what it bought before.
No money of the sub-representative moves here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage, PgAdminSubscription, ResellerProfile
from app.services.billing import is_payg
from app.services.child_application_holds import Agreed, mark_carried_out
from app.services.child_packages import PackageTerms, start_period, terms_of
from app.services.prepaid_shares import Purchase
from app.services.representative_child_period import forget_end, reopen_child
from app.services.representative_groups import group_access, set_child_groups
from app.services.representative_parent_state import subscription_stopped
from app.services.representative_permissions import write_child_permissions
from app.services.representative_share_changes import Family, Portion, ShareMoment, change_portion
from app.services.representative_shares import Share, ShareError

NO_SHARE_YET = "این زیرمجموعه هنوز سهمی از پلن شما ندارد؛ اول برایش حجم ذخیره کنید"
PARENT_ENDED = "اشتراک نمایندهٔ بالادست فعال نیست؛ اول آن را تمدید کنید"
ALREADY_DONE = "این زیرمجموعه همین حالا تمدید شد؛ صفحه را تازه کنید"


@dataclass(frozen=True, slots=True)
class Renewed:
    share: Share
    ends_at: datetime | None
    # False while the panel has not confirmed the new limits yet; the scheduler keeps trying.
    applied: bool


def _aware(moment: datetime | None) -> datetime | None:
    return moment.replace(tzinfo=timezone.utc) if moment is not None and moment.tzinfo is None else moment


def volume_is_fresh(moment: ShareMoment) -> bool:
    """Whether the parent renewed after this sub-representative's own period began."""
    parent_renewed = _aware(moment.parent_sub.last_renewed_at) if moment.parent_sub is not None else None
    sub = moment.child_sub
    began = _aware(sub.last_renewed_at or sub.created_at) if sub is not None else None
    return parent_renewed is not None and began is not None and parent_renewed > began


def new_portion(moment: ShareMoment, package: Share) -> Portion:
    """The share of the period that starts now."""
    if is_payg(moment.parent):
        return Portion(Share(gb=moment.current.total.gb + package.gb, users=package.users))
    if volume_is_fresh(moment):
        return Portion(package, moment.current.period_gb)
    used_gb = max(0, moment.child_use.used_gb - moment.child_use.added.share.gb)
    return Portion(package, used_gb)


async def _profile(session: AsyncSession, shop_id: int) -> ResellerProfile | None:
    return await session.scalar(
        select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)).execution_options(populate_existing=True)
    )


async def _subscription(session: AsyncSession, pg_username: str) -> PgAdminSubscription | None:
    return await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == pg_username)
        .execution_options(populate_existing=True)
    )


async def _give_groups(session: AsyncSession, family: Family, terms: PackageTerms, pg: Any) -> None:
    group_ids = terms.group_ids or tuple(choice.id for choice in (await group_access(pg, family.parent_admin)).choices)
    if group_ids:
        await set_child_groups(session, family, group_ids, client=pg)


async def _check(session: AsyncSession, family: Family, package: ChildPackage, generation: int) -> tuple[ResellerProfile, bool]:
    """The parent's profile, and whether the package is a new one for this sub-representative."""
    parent, child = await _profile(session, family.parent_shop_id), await _profile(session, family.child_shop_id)
    if parent is None or child is None or not child.shares_parent_package:
        raise ShareError(NO_SHARE_YET)
    if await subscription_stopped(session, parent):
        raise ShareError(PARENT_ENDED)
    sub = await _subscription(session, family.child_admin)
    if sub is None:
        raise ShareError(NO_SHARE_YET)
    if int(sub.renew_generation or 0) != generation:
        raise ShareError(ALREADY_DONE)
    return parent, sub.child_package_id != package.id


async def renew_child(
    session: AsyncSession, family: Family, package: ChildPackage, *, generation: int, pg: Any,
    purchase: Purchase = Purchase(), agreed: Agreed | None = None,
) -> Renewed:
    """Start the next period. ``generation`` is the one the form showed, so a repeated form renews once.

    Groups and permissions follow only when the package is a new one: what the parent set by hand since the
    sub-representative got this package stays. With ``agreed`` it is a paid request, closed in the same commit.
    """
    parent, is_new = await _check(session, family, package, generation)
    terms = await terms_of(session, parent, package, pg)
    terms = agreed.over(terms) if agreed is not None else terms
    if is_new:
        # First: it may be refused, and nothing is given or paid yet.
        await _give_groups(session, family, terms, pg)
    ended: list[bool] = []

    async def finish(session: AsyncSession, sub: PgAdminSubscription) -> None:
        if int(sub.renew_generation or 0) != generation:
            raise ShareError(ALREADY_DONE)
        start_period(sub, terms, datetime.now(timezone.utc))
        ended.append(forget_end(sub))
        if is_new:
            await write_child_permissions(session, family.child_shop_id, terms.permissions)
        if agreed is not None and not await mark_carried_out(session, agreed.application_id):
            raise ShareError(ALREADY_DONE)

    result = await change_portion(
        session, family, lambda moment: new_portion(moment, terms.share), pg, purchase, finish=finish,
        application_id=agreed.application_id if agreed is not None else None,
    )
    sub = await _subscription(session, family.child_admin)
    if sub is None:
        raise ShareError(NO_SHARE_YET)
    ends_at = sub.expires_at
    await reopen_child(session, sub, family.child_shop_id, was_cut=ended[-1])
    return Renewed(result.share, ends_at, result.applied)
