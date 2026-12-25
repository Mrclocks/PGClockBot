"""How much work waits under «مالی» and «مشتری‌ها», shown as a number beside them in both menus.

Every part uses the rule of the page it leads to, so the number in the menu is the number of rows that page lists.
One statement reads them all, and the result lives in the short sidebar cache (``panel_sidebar_cache``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, ServiceCancellation, ServiceEmergency, Ticket
from app.services.authz import AuthzContext, authz_from_staff, can_shop
from app.services.finance_payment_list import count_of, payment_list_query
from app.services.finance_tabs import EMERGENCY_PERMISSION
from app.services.operator_queues import delivery_order_ids
from app.services.panel_nav import DOT_CANCEL, DOT_TICKETS
from app.services.service_cancellations import waits_for_operator
from app.services.service_emergency import STATUS_PENDING, STATUS_REVIEW
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.ticket_scope import ticket_shop_clause


@dataclass(frozen=True, slots=True)
class WorkCounts:
    """Open work by kind; a kind the viewer may not handle stays 0."""

    waiting: int = 0  # receipts, by the key of their finance tab
    delivery: int = 0
    cancellations: int = 0
    emergency: int = 0
    tickets: int = 0

    @property
    def finance(self) -> int:
        return self.waiting + self.delivery + self.cancellations + self.emergency

    def by_flag(self, *, unread_tickets: int = 0) -> dict[str, int]:
        """The numbers under the menu's own flags; ``unread_tickets`` are the panel's own tickets with news."""
        return {DOT_CANCEL: self.finance, DOT_TICKETS: self.tickets + max(0, int(unread_tickets or 0))}


NO_WORK = WorkCounts()


def count_queries(shop_id: int | None) -> dict[str, tuple[str, Select[tuple[int]]]]:
    """Kind of work to the permission it needs and its count, for one shop (``None`` = the platform)."""
    ids = delivery_order_ids(shop_id)
    return {
        "waiting": ("payments", count_of(payment_list_query(shop_id, waiting=True))),
        "delivery": ("orders", select(func.count()).select_from(Order).where(Order.id.in_(select(ids.c.order_id)))),
        "cancellations": ("orders", select(func.count()).select_from(ServiceCancellation).where(
            ServiceCancellation.reseller_id == shop_id, waits_for_operator())),
        "emergency": (EMERGENCY_PERMISSION, select(func.count()).select_from(ServiceEmergency).where(
            ServiceEmergency.shop_id == shop_id, ServiceEmergency.status.in_((STATUS_PENDING, STATUS_REVIEW)))),
        "tickets": ("tickets", select(func.count()).select_from(Ticket).where(
            Ticket.status == "open", ticket_shop_clause(shop_id))),
    }


async def read_work_counts(session: AsyncSession, staff: Mapping[str, Any]) -> WorkCounts:
    """The open work ``staff`` may handle in their own shop; nothing for someone without one."""
    try:
        shop_id = resolve_shop_scope_id(dict(staff))
    except ShopScopeError:
        return NO_WORK
    return await work_counts_for(session, shop_id, authz_from_staff(dict(staff)))


async def work_counts_for(session: AsyncSession, shop_id: int | None, authz: AuthzContext) -> WorkCounts:
    """The open work of one shop (``None`` = the platform) that ``authz`` may handle, in one statement."""
    queries = {kind: query for kind, (need, query) in count_queries(shop_id).items() if can_shop(authz, need)}
    if not queries:
        return NO_WORK
    row = (await session.execute(select(*(query.scalar_subquery().label(kind) for kind, query in queries.items())))).one()
    return WorkCounts(**{kind: int(getattr(row, kind) or 0) for kind in queries})
