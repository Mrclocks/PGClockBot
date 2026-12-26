"""Volume and users somebody added to a representative's admin directly on the panel.

The panel's live limit is what a representative really has. The database records only what was sold
(the package and the bought extras), because only that is priced. The difference was added by hand:
it is worked out from the two and carried over by everything that writes a limit, so a renewal, a
bought extra or a new split of a family never takes it away and never charges for it.

A limit lowered by hand counts for sales until the next period, which starts with what was paid
for. No limit at all next to a recorded one is not read as «unlimited»: a lost limit looks the same.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.pg_quota import extract_admin_capacity
from app.services.pg_read_cache import uncached_reads
from app.services.representative_shares import (
    KEPT_BY_PARENT,
    NOTHING,
    Share,
    limits_are_pending,
    shares_by_parent,
    shares_passed_on,
    unconfirmed_admins,
)

logger = logging.getLogger(__name__)

# A sale or a new split may land between the two reads of the record; then the panel is read again.
READ_TRIES = 3
UNREADABLE_CAPACITY = "سقف حجم و کاربر این ادمین از پاسارگارد خوانده نشد؛ اتصال پنل را بررسی و دوباره تلاش کنید"


class PgCapacityUnreadable(ValueError):
    """The admin's limits could not be read from PasarGuard, so no capacity may be recorded."""


@dataclass(frozen=True, slots=True)
class LiveLimits:
    """An admin's limits on the panel: bytes and users; 0 is unlimited."""

    volume_bytes: int = 0
    users: int = 0


@dataclass(frozen=True, slots=True)
class HandAdded:
    volume_bytes: int = 0
    users: int = 0

    @property
    def share(self) -> Share:
        """In whole gigabytes, rounded down: never promises more than there is."""
        return Share(gb=self.volume_bytes // int(GB), users=self.users)


NONE_ADDED = HandAdded()


@dataclass(frozen=True, slots=True)
class _Recorded:
    """What the admin was sold and passed on, with the version of its limits."""

    total: Share
    passed_on: Share
    version: int


async def read_live_limits(pg: Any, pg_username: str) -> LiveLimits:
    """The admin's live limits; a failed read raises instead of looking like «unlimited»."""
    try:
        with uncached_reads():
            admin = await pg.get_admin(pg_username) if pg_username else None
    except Exception:
        logger.warning("reading the limits of admin %s failed", pg_username, exc_info=True)
        raise PgCapacityUnreadable(UNREADABLE_CAPACITY) from None
    if not isinstance(admin, dict) or not admin:
        raise PgCapacityUnreadable(UNREADABLE_CAPACITY)
    return live_limits_of(admin)


def live_limits_of(admin: Mapping[str, Any]) -> LiveLimits:
    role = admin.get("role") if isinstance(admin.get("role"), dict) else None
    return LiveLimits(*extract_admin_capacity(dict(admin), role))


async def included_by_plan(session: AsyncSession, sub: PgAdminSubscription) -> Share:
    """What the package itself holds; the shop's package when the subscription never stored one."""
    row = (await session.execute(
        select(ResellerPlan.included_gb, ResellerPlan.included_users)
        .where(ResellerPlan.id == (sub.plan_id or _shop_plan(sub.pg_username)))
    )).first()
    return Share(gb=max(0, int(row[0] or 0)), users=max(0, int(row[1] or 0))) if row is not None else NOTHING


def _shop_plan(pg_username: str) -> Any:
    return (
        select(ResellerProfile.plan_id)
        .where(ResellerProfile.pg_admin_username == pg_username, ResellerProfile.plan_id.is_not(None))
        .order_by(ResellerProfile.id).limit(1).scalar_subquery()
    )


async def _recorded(session: AsyncSession, pg_username: str) -> _Recorded | None:
    """None without a subscription, or while the panel has not confirmed the last split."""
    sub = PgAdminSubscription
    row = (await session.execute(
        select(
            sub.base_gb, sub.extra_gb_purchased, sub.base_users, sub.extra_users_purchased, sub.limits_version,
            ResellerPlan.included_gb, ResellerPlan.included_users,
        )
        .outerjoin(ResellerPlan, ResellerPlan.id == func.coalesce(sub.plan_id, _shop_plan(pg_username)))
        .where(sub.pg_username == pg_username)
    )).first()
    if row is None or await limits_are_pending(session, pg_username):
        return None
    base_gb, extra_gb, base_users, extra_users, version, included_gb, included_users = (
        max(0, int(value or 0)) for value in row
    )
    # Old rows never got a base; the package they were sold says it.
    total = Share(gb=(base_gb or included_gb) + extra_gb, users=(base_users or included_users) + extra_users)
    return _Recorded(total, await shares_passed_on(session, pg_username), version)


def _added(live: int, own: int, is_limited: bool) -> int:
    return max(0, live - own) if live > 0 and is_limited else 0


def _difference(total: Share, passed_on: Share, live: LiveLimits) -> HandAdded:
    return HandAdded(
        volume_bytes=_added(live.volume_bytes, (total.gb - passed_on.gb) * int(GB), total.gb > 0),
        users=_added(live.users, total.users - passed_on.users, total.users > 0),
    )


async def hand_added_in(session: AsyncSession, pg_username: str | None, live: LiveLimits | None) -> HandAdded:
    """What was added by hand, from limits the caller has just read; for showing and checking only."""
    recorded = await _recorded(session, (pg_username or "").strip()) if live is not None else None
    if recorded is None or live is None:
        return NONE_ADDED
    return _difference(recorded.total, recorded.passed_on, live)


async def read_hand_added(session: AsyncSession, pg: Any, pg_username: str | None) -> HandAdded:
    """What was added by hand now; call it before the record changes.

    ``PgCapacityUnreadable`` when the panel is silent, so nothing is written over a limit nobody has
    seen. Nothing while a new split waits for the panel: its limit and the record do not match then.
    """
    uname = (pg_username or "").strip()
    for _try in range(READ_TRIES):
        recorded = await _recorded(session, uname)
        if recorded is None or recorded.total == NOTHING:
            return NONE_ADDED
        live = await read_live_limits(pg, uname)
        if await _recorded(session, uname) == recorded:
            return _difference(recorded.total, recorded.passed_on, live)
    return NONE_ADDED


def limits_with(total: Share, passed_on: Share, added: HandAdded) -> LiveLimits:
    """The limits an admin must have on the panel; an unlimited axis stays unlimited.

    The admin always keeps a little, because 0 would mean «unlimited».
    """
    volume = (total.gb - passed_on.gb) * int(GB) + added.volume_bytes
    users = total.users - passed_on.users + added.users
    return LiveLimits(
        volume_bytes=max(KEPT_BY_PARENT * int(GB), volume) if total.gb > 0 else 0,
        users=max(KEPT_BY_PARENT, users) if total.users > 0 else 0,
    )


def with_added(total: Share, added: HandAdded) -> Share:
    """The whole of a recorded total and what was added to it; an unlimited axis stays unlimited."""
    extra = added.share
    return Share(
        gb=total.gb + extra.gb if total.gb > 0 else 0, users=total.users + extra.users if total.users > 0 else 0
    )


def shown_total(recorded: Share, live: LiveLimits | None) -> Share:
    """The capacity to show: the panel's own number, or the recorded one where the panel gives none."""
    if live is None:
        return recorded
    return Share(gb=-(-live.volume_bytes // int(GB)) or recorded.gb, users=live.users or recorded.users)


async def hand_added_among(
    session: AsyncSession, recorded: Mapping[str, Share], admins: Iterable[Mapping[str, Any]]
) -> Share:
    """What was added by hand to these admins together; ``recorded`` is each one's whole recorded total."""
    live = {name: live_limits_of(admin) for admin in admins if (name := str(admin.get("username") or "")) in recorded}
    waiting, shared = await unconfirmed_admins(session, list(live)), await shares_by_parent(session, list(live))
    added = [
        _difference(recorded[name], shared.get(name, NOTHING), limits)
        for name, limits in live.items() if name not in waiting
    ]
    return Share(gb=sum(one.share.gb for one in added), users=sum(one.share.users for one in added))
