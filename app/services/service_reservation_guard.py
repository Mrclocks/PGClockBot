"""Whether a service has an open reservation, for modules the reservation service itself imports.

Automatic renewal and its one-time offer must not run beside a paid reservation; they ask here so
they do not import the reservation service (which imports them).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ServiceReservation
from app.services.service_reservation_settings import OPEN_STATUSES

AUTOMATION_BLOCKED = "این سرویس بستهٔ رزروشده دارد؛ اول رزرو را لغو کنید و بعد تمدید خودکار را روشن کنید."


async def has_open_reservation(session: AsyncSession, service_id: int) -> bool:
    found = await session.scalar(
        select(ServiceReservation.id)
        .where(ServiceReservation.service_id == int(service_id), ServiceReservation.status.in_(OPEN_STATUSES))
        .limit(1)
    )
    return found is not None


async def assert_no_open_reservation(session: AsyncSession, service_id: int) -> None:
    if await has_open_reservation(session, service_id):
        raise ValueError(AUTOMATION_BLOCKED)
