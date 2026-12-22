"""Whether the finance pages show the emergency and reservation desks: only for a shop that uses them.

Both features are off until a shop turns them on, so their tabs would be empty pages for everyone else. A desk with
rows from before the switch was turned off stays listed, because an open request still needs an answer and a
reservation holds the customer's money. Hiding a tab changes no right: the page itself still opens for its staff.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ServiceEmergency, ServiceReservation
from app.services.finance_tabs import FinanceTabAccess, emergency_scope, finance_tab_access, reservation_scope
from app.services.service_emergency_settings import ENABLED_KEY as EMERGENCY_KEY
from app.services.service_reservation_settings import ENABLED_KEY as RESERVATION_KEY
from app.services.users import get_all_settings, on

EMERGENCY = "emergency"
RESERVATIONS = "reservations"


async def _in_use(
    session: AsyncSession, staff: dict, scope: Callable[[dict], int | None], key: str,
    model: type[ServiceEmergency] | type[ServiceReservation],
) -> bool:
    shop_id = scope(staff)
    if on((await get_all_settings(session, reseller_id=shop_id)).get(key)):
        return True
    own_rows = model.shop_id.is_(None) if shop_id is None else model.shop_id == shop_id
    return await session.scalar(select(model.id).where(own_rows).limit(1)) is not None


async def visible_finance_tabs(session: AsyncSession, staff: dict, *, current: str = "") -> FinanceTabAccess:
    """The finance tabs of ``staff`` without the desks nobody uses; the ``current`` page always keeps its tab."""
    access = finance_tab_access(staff)
    if access.emergency and current != EMERGENCY:
        used = await _in_use(session, staff, emergency_scope, EMERGENCY_KEY, ServiceEmergency)
        access = replace(access, emergency=used)
    if access.reservations and current != RESERVATIONS:
        used = await _in_use(session, staff, reservation_scope, RESERVATION_KEY, ServiceReservation)
        access = replace(access, reservations=used)
    return access
