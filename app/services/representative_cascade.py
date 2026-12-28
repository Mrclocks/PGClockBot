"""Cut a sub-representative's service when it or its parent stays stopped, and bring it back afterwards.

The cut is an ordinary shop hold (``account_holds``) placed by the system, so it is carried out,
retried and undone like the owner's own: only what it turned off comes back, and a sub-representative
that was turned off separately stays off. The state is derived anew on every pass, so a missed or
repeated pass changes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AccountHold, ResellerProfile
from app.services.account_hold_guard import OPEN_STATUSES
from app.services.account_hold_notices import notify_hold
from app.services.account_holds import (
    KIND_SHOP,
    PLATFORM_SCOPE,
    STATUS_RELEASING,
    HoldRequest,
    open_shop_hold,
    start_release,
    sync_shop_bots,
)
from app.services.representative_parent_state import ChildState, child_state, children_query

logger = logging.getLogger(__name__)

CASCADE_ACTOR = "سیستم (توقف نمایندهٔ بالادست)"
CASCADE_REASON = "اشتراک یا حساب نمایندهٔ بالادست متوقف است"
OWN_END_REASON = "زمان این زیرمجموعه تمام شده است"
PAGE = 200


async def _open_holds(session: AsyncSession, shop_ids: list[int]) -> dict[int, AccountHold]:
    rows = await session.scalars(select(AccountHold).where(
        AccountHold.kind == KIND_SHOP, AccountHold.target_user_id.in_(shop_ids), AccountHold.status.in_(OPEN_STATUSES),
    ))
    return {int(hold.target_user_id): hold for hold in rows}


def _reason(state: ChildState, now: datetime) -> str | None:
    """Why this sub-representative must be off now; None when it must not."""
    if not state.cut_now(now):
        return None
    return OWN_END_REASON if state.own_ended else CASCADE_REASON


async def _cut(session: AsyncSession, shop_id: int, reason: str) -> None:
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    if profile is None:
        return
    request = HoldRequest(actor=CASCADE_ACTOR, reason=reason, placed_by_shop_id=PLATFORM_SCOPE)
    hold = await open_shop_hold(session, profile=profile, request=request)
    hold_id = int(hold.id)
    await session.commit()
    await sync_shop_bots(session, [shop_id])
    await notify_hold(session, hold_id, disabled=True)


async def _settle(session: AsyncSession, shop_id: int, reason: str | None) -> bool:
    """Bring one sub-representative to its derived state; True when something changed."""
    hold = (await _open_holds(session, [shop_id])).get(shop_id)
    if reason is not None and hold is None:
        await _cut(session, shop_id, reason)
        return True
    if reason is None and hold is not None and hold.actor == CASCADE_ACTOR and hold.status != STATUS_RELEASING:
        await start_release(session, hold)
        return True
    return False


async def _wanted(session: AsyncSession, after: int, now: datetime) -> tuple[int, dict[int, str | None]]:
    """One page of sub-representatives: the next cursor (0 at the end) and why each must be cut, or None."""
    query, child = children_query()
    rows = (await session.execute(query.where(child.id > after).order_by(child.id).limit(PAGE))).all()
    states = [child_state(row, now) for row in rows]
    cursor = int(rows[-1][0].id) if len(rows) == PAGE else 0
    holds = await _open_holds(session, [state.child_shop_id for state in states])
    wanted: dict[int, str | None] = {}
    for state in states:
        reason, hold = _reason(state, now), holds.get(state.child_shop_id)
        if (reason is not None) != (hold is not None):
            wanted[state.child_shop_id] = reason
    return cursor, wanted


async def settle_child(session: AsyncSession, shop_id: int) -> None:
    """Bring one sub-representative to its derived state now, right after a change that decides it."""
    query, child = children_query()
    row = (await session.execute(query.where(child.user_id == int(shop_id)).limit(1))).first()
    if row is not None:
        now = datetime.now(timezone.utc)
        await _settle(session, int(shop_id), _reason(child_state(row, now), now))


async def settle_children(session_factory: Callable[[], Any]) -> list[int]:
    """Scheduler pass over every sub-representative; returns the shops whose state changed."""
    now = datetime.now(timezone.utc)
    changed: list[int] = []
    cursor = 0
    while True:
        async with session_factory() as session:
            cursor, wanted = await _wanted(session, cursor, now)
        for shop_id, reason in wanted.items():
            async with session_factory() as session:
                try:
                    if await _settle(session, shop_id, reason):
                        changed.append(shop_id)
                except Exception:
                    logger.exception("settling sub-representative shop=%s failed", shop_id)
        if not cursor:
            return changed
