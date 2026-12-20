"""Read-only checks of staff service holds, for the paths a hold must stop.

A held service is off on purpose: the customer may not use or change it, and no renewal, add-on,
resume or bulk re-enable may turn it back on. This module only reads and marks the hold table, so
the order, renewal, freeze and account-hold services can import it without importing the hold
service itself.
"""

from __future__ import annotations

import html
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import ServiceHold, UserService

STATUS_APPLYING = "applying"
STATUS_DISABLING = "disabling"
STATUS_HELD = "held"
STATUS_RELEASING = "releasing"
STATUS_ENABLING = "enabling"
STATUS_RELEASED = "released"
# The service was removed meanwhile: the hold ends without turning anything back on.
STATUS_CLOSED = "closed"
OPEN_STATUSES = (STATUS_APPLYING, STATUS_DISABLING, STATUS_HELD, STATUS_RELEASING, STATUS_ENABLING)
RESTORE_ACTIVE = "active"

SERVICE_HELD_REFUSAL = "این سرویس توسط مدیریت غیرفعال شده است و تا فعال‌سازی دوباره قابل استفاده یا تغییر نیست"


@dataclass(frozen=True, slots=True)
class HoldMark:
    """What a service list shows about an open hold."""

    status: str
    reason: str


def open_hold_clause() -> ColumnElement[bool]:
    """``UserService`` rows with an open hold (for list filters and cleanup exclusion)."""
    return exists().where(ServiceHold.service_id == UserService.id, ServiceHold.status.in_(OPEN_STATUSES))


async def open_hold(session: AsyncSession, service_id: int) -> ServiceHold | None:
    return await session.scalar(
        select(ServiceHold).where(ServiceHold.service_id == int(service_id), ServiceHold.status.in_(OPEN_STATUSES))
    )


async def hold_marks(session: AsyncSession, service_ids: Collection[int]) -> dict[int, HoldMark]:
    """Open holds of these services, keyed by service id, in one query."""
    ids = {int(i) for i in service_ids}
    if not ids:
        return {}
    rows = await session.execute(
        select(ServiceHold.service_id, ServiceHold.status, ServiceHold.reason).where(
            ServiceHold.service_id.in_(ids), ServiceHold.status.in_(OPEN_STATUSES)
        )
    )
    return {int(sid): HoldMark(str(status), str(reason or "")) for sid, status, reason in rows.all()}


async def held_service_ids(session: AsyncSession, service_ids: Collection[int]) -> frozenset[int]:
    return frozenset(await hold_marks(session, service_ids))


async def is_service_admin_held(session: AsyncSession, service_id: int | None) -> bool:
    if not service_id:
        return False
    found = await session.scalar(
        select(ServiceHold.id).where(
            ServiceHold.service_id == int(service_id), ServiceHold.status.in_(OPEN_STATUSES)
        ).limit(1)
    )
    return found is not None


async def assert_service_not_admin_held(session: AsyncSession, service_id: int | None) -> None:
    """Raise the customer's message when staff turned this service off."""
    if await is_service_admin_held(session, service_id):
        raise ValueError(SERVICE_HELD_REFUSAL)


async def admin_held_pg_user_ids(
    session: AsyncSession, pg_user_ids: Iterable[int], *, except_hold_id: int | None = None
) -> set[int]:
    """Panel users among ``pg_user_ids`` that an open service hold covers."""
    ids = {int(i) for i in pg_user_ids}
    if not ids:
        return set()
    query = select(ServiceHold.pg_user_id).where(
        ServiceHold.pg_user_id.in_(ids), ServiceHold.status.in_(OPEN_STATUSES)
    )
    if except_hold_id is not None:
        query = query.where(ServiceHold.id != int(except_hold_id))
    return {int(i) for i in await session.scalars(query)}


async def restore_after_hold(session: AsyncSession, pg_user_ids: Iterable[int]) -> set[int]:
    """Users a re-enable must skip because a service hold covers them; its release turns them on.

    A hold that found the user already off would leave it off at release; the path asking wanted
    it on again, so the hold now restores it. The caller commits.
    """
    held = await admin_held_pg_user_ids(session, pg_user_ids)
    if held:
        await session.execute(
            update(ServiceHold)
            .where(
                ServiceHold.pg_user_id.in_(held),
                ServiceHold.status.in_(OPEN_STATUSES),
                ServiceHold.restore_status.is_(None),
            )
            .values(restore_status=RESTORE_ACTIVE)
            .execution_options(synchronize_session=False)
        )
    return held


def held_card_text(service_name: str, reason: str) -> str:
    """The customer's card of a held service (Telegram HTML; every value escaped)."""
    lines = [
        f"👤 <code>{html.escape(service_name)}</code>",
        "",
        "📶 وضعیت: <b>⛔ غیرفعال توسط مدیریت</b>",
    ]
    if reason:
        lines.append(f"📝 علت: {html.escape(reason)}")
    lines += ["", "زمان باقی‌ماندهٔ سرویس حفظ می‌شود. تا فعال شدن دوباره، تمدید، تغییر یا استفاده از این سرویس ممکن نیست."]
    return "\n".join(lines)
