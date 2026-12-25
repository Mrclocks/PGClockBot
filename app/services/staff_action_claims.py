"""Run a staff action once per request key, also when the answer of the panel never arrives.

The staff record is written and committed before the action, under the request key of the window it was sent from. A
second submit of the same key finds the record and does nothing. When the action is refused for certain the record is
taken back, so the same window can try again; when the outcome is unknown it stays, and repeating is not offered.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ShopStaffAction
from app.services.db_safe import rollback_quiet
from app.services.pasarguard import PasarGuardError
from app.services.shop_manual_adjust import EXPIRED_FORM, ManualAdjustError, parse_request_key
from app.services.staff_audit import StaffActor, add_staff_action
from app.services.volume_allocation import is_hard_panel_rejection

logger = logging.getLogger(__name__)

UNKNOWN_OUTCOME = "پاسخ پنل نرسید و معلوم نیست انجام شده باشد؛ پیش از تکرار، وضعیت را ببینید"


class UnknownOutcome(RuntimeError):
    """The action may have happened; the message is safe to show."""


@dataclass(frozen=True, slots=True)
class ClaimedAction:
    """What the staff record says about the action."""

    action: str
    target_type: str
    target_id: int | None  # None for a thing the action makes; its id is written once it exists
    reason: str | None = None
    amount: int | None = None


async def _claim(session: AsyncSession, actor: StaffActor, what: ClaimedAction, key: str) -> int | None:
    """The id of the new record, or None when this key was already used for the same action."""
    try:
        record = add_staff_action(
            session, actor, action=what.action, target_type=what.target_type, target_id=what.target_id,
            amount=what.amount, reason=what.reason, request_key=key,
        )
        await session.commit()
        return int(record.id)
    except IntegrityError:
        await rollback_quiet(session)
    earlier = await session.scalar(select(ShopStaffAction).where(ShopStaffAction.request_key == key))
    target_id = what.target_id if what.target_id is not None or earlier is None else earlier.target_id
    if earlier is None or (earlier.shop_id, earlier.action, earlier.target_id, earlier.actor_user_id) != (
        actor.shop_id, what.action, target_id, actor.user_id
    ):
        raise ManualAdjustError(EXPIRED_FORM)
    return None


async def _name_target(session: AsyncSession, record_id: int, target_id: int) -> None:
    """Write which thing the action made; the action itself is done, so a failure here only leaves the record without it."""
    try:
        await session.execute(update(ShopStaffAction).where(ShopStaffAction.id == record_id).values(target_id=target_id))
        await session.commit()
    except SQLAlchemyError:
        logger.warning("staff record has no target record=%s", record_id, exc_info=True)
        await rollback_quiet(session)


async def _take_back(session: AsyncSession, record_id: int) -> None:
    await rollback_quiet(session)
    await session.execute(delete(ShopStaffAction).where(ShopStaffAction.id == record_id))
    await session.commit()


def is_certain_refusal(exc: BaseException) -> bool:
    """Whether nothing can have changed: a rule said no, or the panel itself answered with a refusal."""
    source = exc.__cause__ if isinstance(exc, ValueError) and exc.__cause__ is not None else exc
    if isinstance(source, PasarGuardError):
        return is_hard_panel_rejection(source)
    if isinstance(source, (httpx.HTTPError, asyncio.TimeoutError)):
        return False
    return isinstance(source, (ValueError, PermissionError))


async def run_once(
    session: AsyncSession, actor: StaffActor, what: ClaimedAction, *, request_key: object, work: Callable[[], Awaitable[int | None]]
) -> bool:
    """Do ``work`` once for ``request_key``; False when it was already done. Raises ``UnknownOutcome`` or its refusal.

    ``work`` returns the id of what it made when ``what`` could not name it before.
    """
    record_id = await _claim(session, actor, what, parse_request_key(request_key))
    if record_id is None:
        return False
    try:
        made_id = await work()
    except Exception as exc:
        if is_certain_refusal(exc):
            await _take_back(session, record_id)
            raise
        logger.warning("staff action outcome unknown action=%s target=%s", what.action, what.target_id, exc_info=True)
        await rollback_quiet(session)
        raise UnknownOutcome(UNKNOWN_OUTCOME) from exc
    if what.target_id is None and made_id is not None:
        await _name_target(session, record_id, int(made_id))
    return True
