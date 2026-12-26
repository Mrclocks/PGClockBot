"""Staff turn one customer service off with a reason, keeping its time, and back on later.

Placing a hold authorizes the staff against the service, locks the service row, refuses while an
order is being applied to it, and saves the hold with its audit record in one commit. A service
the customer paused hands its saved time over to the hold. From then on every customer action,
order and re-enable path refuses the service (``service_hold_guard``). The panel work runs in
``service_hold_runner`` right after the commit and is retried by the job.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import BotUser, Order, OrderStatus, OrgPrincipal, ResellerProfile, ServiceFreeze, ServiceHold, UserService
from app.services.account_holds import clean_reason
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.org_principals import DEPTH_TWO
from app.services.platform_identity import is_explicit_owner_staff
from app.services.service_cancellations import lock_service_mutation
from app.services.service_freeze_settings import OPEN_STATUSES as FREEZE_OPEN, STATUS_CLOSED as FREEZE_CLOSED
from app.services.service_freeze_settings import STATUS_FROZEN
from app.services.service_hold_access import (
    ServiceTarget,
    assert_holdable,
    assert_may_release,
    may_hold_services,
    may_release,
    service_target,
)
from app.services.service_hold_guard import (
    OPEN_STATUSES,
    RESTORE_ACTIVE,
    STATUS_APPLYING,
    STATUS_DISABLING,
    STATUS_HELD,
    STATUS_RELEASED,
    STATUS_RELEASING,
    open_hold,
)
from app.services.service_hold_runner import RELEASED_ACTION, advance_quietly, notify_released
from app.services.shop_scope import shop_owner_id
from app.services.staff_audit import actor_from_staff, add_staff_action

logger = logging.getLogger(__name__)

HOLD_ACTION = "service_hold"
ALREADY_HELD = "این سرویس از قبل غیرفعال است"
NOT_HELD = "این سرویس غیرفعال نیست"
BUSY = "تغییری روی این سرویس در حال انجام است؛ کمی بعد دوباره تلاش کنید"
LIST_LIMIT = 50
STATUS_LABELS = {
    STATUS_APPLYING: "⏳ در حال غیرفعال‌سازی",
    STATUS_DISABLING: "⏳ در حال غیرفعال‌سازی",
    STATUS_HELD: "⛔ غیرفعال توسط مدیریت",
    STATUS_RELEASING: "⏳ در حال فعال‌سازی دوباره",
    "enabling": "⏳ در حال فعال‌سازی دوباره",
}


@dataclass(frozen=True, slots=True)
class StaffHoldRow:
    """What staff see about an open hold on one service."""

    status: str
    label: str
    reason: str
    actor: str
    created_at: datetime | None
    releasable: bool


async def _assert_no_order_in_flight(session: AsyncSession, service_id: int) -> None:
    """A paid order being applied would turn the user on after the hold saved its time."""
    busy = await session.scalar(
        select(Order.id).where(
            Order.service_id == int(service_id),
            or_(Order.status == OrderStatus.DELIVERING.value, Order.service_mutation_pending.is_(True)),
        ).limit(1)
    )
    if busy is not None:
        raise ValueError(BUSY)


async def _take_over_freeze(session: AsyncSession, service_id: int) -> dict[str, Any] | None:
    """Close the customer's pause and keep its saved time in the hold; None when there is none."""
    freeze = await session.scalar(
        select(ServiceFreeze).where(ServiceFreeze.service_id == int(service_id), ServiceFreeze.status.in_(FREEZE_OPEN))
    )
    if freeze is None:
        return None
    closed = await session.execute(
        update(ServiceFreeze).where(ServiceFreeze.id == int(freeze.id), ServiceFreeze.status == STATUS_FROZEN)
        .values(status=FREEZE_CLOSED).execution_options(synchronize_session=False)
    )
    if closed.rowcount != 1:
        raise ValueError(BUSY)
    return {
        "status": STATUS_DISABLING, "remaining_seconds": int(freeze.remaining_seconds),
        "frozen_expire": freeze.frozen_expire, "restore_status": RESTORE_ACTIVE, "captured_at": None,
    }


async def _claim_hold(session: AsyncSession, target: ServiceTarget, *, reason: str, actor: str) -> ServiceHold:
    service = target.service
    await lock_service_mutation(session, int(service.id))
    # Read again under the lock: a transfer accepted meanwhile moved the service to its new owner.
    await session.refresh(service)
    assert_holdable(service)
    await _assert_no_order_in_flight(session, int(service.id))
    seeded = await _take_over_freeze(session, int(service.id)) or {"status": STATUS_APPLYING}
    row = ServiceHold(
        service_id=int(service.id), shop_id=service.shop_id, user_id=int(service.bot_user_id),
        pg_user_id=int(service.pg_user_id), reason=reason, actor=actor[:128],
        placed_by_shop_id=int(target.placed_by_shop_id), **seeded,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise ValueError(ALREADY_HELD) from None
    return row


def _audit(session: AsyncSession, staff: dict[str, Any], target: ServiceTarget, *, action: str,
           reason: str | None) -> str:
    actor = actor_from_staff(staff, shop_id=target.placed_by_shop_id or None)
    add_staff_action(session, actor, action=action, target_type="service", target_id=int(target.service.id),
                     reason=reason)
    return actor.label


async def _notice_target(session: AsyncSession, service: UserService) -> list[NoticeTarget]:
    telegram_id = await session.scalar(select(BotUser.telegram_id).where(BotUser.id == int(service.bot_user_id)))
    if not telegram_id:
        return []
    return [NoticeTarget(int(service.bot_user_id), int(telegram_id), service.shop_id, service.pg_username or "",
                         int(service.id))]


async def hold_service(session: AsyncSession, staff: dict[str, Any], service_id: int, reason_raw: object) -> ServiceHold:
    """Turn the service off; raises ``PermissionError`` or ``ValueError`` with a message to show."""
    target = await service_target(session, staff, service_id)
    assert_holdable(target.service)
    reason = clean_reason(reason_raw)
    try:
        actor = _audit(session, staff, target, action=HOLD_ACTION, reason=reason)
        row = await _claim_hold(session, target, reason=reason, actor=actor)
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    await notify_customers(session, await _notice_target(session, target.service), action=HOLD_ACTION, reason=reason)
    await advance_quietly(session, row)
    return row


async def release_service(session: AsyncSession, staff: dict[str, Any], service_id: int) -> ServiceHold:
    """Turn a held service back on with its saved time; raises ``PermissionError`` or ``ValueError``."""
    target = await service_target(session, staff, service_id)
    row = await open_hold(session, int(target.service.id))
    if row is None:
        raise ValueError(NOT_HELD)
    await assert_may_release(session, staff, row, target)
    actor = _audit(session, staff, target, action=RELEASED_ACTION, reason=None)
    if row.status == STATUS_APPLYING:
        # The panel was never touched: nothing to turn back on.
        moved_to = STATUS_RELEASED
    elif row.status == STATUS_HELD:
        moved_to = STATUS_RELEASING
    else:
        await session.rollback()
        raise ValueError(BUSY)
    result = await session.execute(
        update(ServiceHold).where(ServiceHold.id == int(row.id), ServiceHold.status == row.status)
        .values(status=moved_to, released_by=actor[:128]).execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError(BUSY)
    await session.commit()
    await session.refresh(row)
    if moved_to == STATUS_RELEASED:
        await notify_released(session, row, target.service)
    else:
        await advance_quietly(session, row)
    return row


def _label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


async def staff_hold_rows(session: AsyncSession, staff: dict[str, Any], service_ids: list[int]) -> dict[int, StaffHoldRow]:
    """Open holds of the listed services (one query), with whether this staff may lift each."""
    ids = {int(i) for i in service_ids}
    if not ids:
        return {}
    holds = (await session.scalars(
        select(ServiceHold).where(ServiceHold.service_id.in_(ids), ServiceHold.status.in_(OPEN_STATUSES))
    )).all()
    rows: dict[int, StaffHoldRow] = {}
    for hold in holds:
        rows[int(hold.service_id)] = StaffHoldRow(
            status=hold.status, label=_label(hold.status), reason=hold.reason or "", actor=hold.actor or "",
            created_at=hold.created_at, releasable=await _may_release_quietly(session, staff, hold),
        )
    return rows


async def _may_release_quietly(session: AsyncSession, staff: dict[str, Any], hold: ServiceHold) -> bool:
    if is_explicit_owner_staff(staff):
        return True
    try:
        target = await service_target(session, staff, int(hold.service_id))
    except (PermissionError, ValueError):
        return False
    return await may_release(session, staff, hold, target)


async def _reachable_shop_ids(session: AsyncSession, staff: dict[str, Any]) -> list[int]:
    """The staff's own shop and the level-2 shops directly under it."""
    own = shop_owner_id(staff)
    if own is None:
        return []
    parent = await session.scalar(
        select(OrgPrincipal.id).join(ResellerProfile, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(ResellerProfile.user_id == int(own)).limit(1)
    )
    children = [] if parent is None else list(await session.scalars(
        select(ResellerProfile.user_id).join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(OrgPrincipal.parent_id == int(parent), OrgPrincipal.depth == DEPTH_TWO)
    ))
    return [int(own), *(int(c) for c in children)]


@dataclass(frozen=True, slots=True)
class HeldServiceLine:
    hold_id: int
    service_id: int
    customer_id: int
    service_name: str
    hold: StaffHoldRow


async def _visible_holds(session: AsyncSession, staff: dict[str, Any]) -> ColumnElement[bool]:
    """The open holds this staff may see: all of them for the owner, otherwise those of the shops they reach."""
    is_open = ServiceHold.status.in_(OPEN_STATUSES)
    if is_explicit_owner_staff(staff):
        return is_open
    return and_(is_open, ServiceHold.shop_id.in_(await _reachable_shop_ids(session, staff)))


async def count_held_services(session: AsyncSession, staff: dict[str, Any]) -> int:
    """How many services ``list_held_services`` holds for this staff; 0 for one who may not see the list."""
    if not may_hold_services(staff):
        return 0
    counted = select(func.count(ServiceHold.id)).join(UserService, UserService.id == ServiceHold.service_id)
    return int(await session.scalar(counted.where(await _visible_holds(session, staff))) or 0)


async def list_held_services(
    session: AsyncSession, staff: dict[str, Any], *, before_id: int | None = None, limit: int = LIST_LIMIT
) -> tuple[list[HeldServiceLine], bool]:
    """Held services this staff may see, newest hold first, one keyset page; and whether more remain."""
    query = select(ServiceHold, UserService.pg_username).join(
        UserService, UserService.id == ServiceHold.service_id
    ).where(await _visible_holds(session, staff))
    if before_id is not None:
        query = query.where(ServiceHold.id < int(before_id))
    found = (await session.execute(query.order_by(ServiceHold.id.desc()).limit(limit + 1))).all()
    lines = []
    for hold, name in found[:limit]:
        row = StaffHoldRow(hold.status, _label(hold.status), hold.reason or "", hold.actor or "", hold.created_at,
                           await _may_release_quietly(session, staff, hold))
        lines.append(HeldServiceLine(int(hold.id), int(hold.service_id), int(hold.user_id), str(name or ""), row))
    return lines, len(found) > limit
