"""Shop-scoped pending-queue counts for admin / reseller hub badges.

Each count comes from ``operator_queues``, the same definition the list behind the badge pages
through, so a badge never promises more items than tapping it shows.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import operator_queues
from app.services.db_safe import rollback_quiet
from app.services.numbers import to_fa_digits

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PendingCounts:
    """Operator queue sizes for one shop (``shop_id=None`` = platform)."""

    payments: int = 0
    tickets: int = 0
    cancellations: int = 0
    # Orders with an open delivery failure or paid but still without their delivery.
    deliveries: int = 0

    @property
    def total(self) -> int:
        return int(self.payments) + int(self.tickets) + int(self.cancellations) + int(self.deliveries)


async def count_pending_payments(session: AsyncSession, *, shop_id: int | None) -> int:
    return await operator_queues.count_pending_receipts(session, shop_id=shop_id)


async def count_open_tickets(session: AsyncSession, *, shop_id: int | None) -> int:
    """Tickets waiting for staff: an answered ticket waits for the customer, so it is not in the queue."""
    return await operator_queues.count_tickets(session, shop_id=shop_id)


async def pending_counts(
    session: AsyncSession, *, shop_id: int | None
) -> PendingCounts:
    """All hub badges for one tenant. ``shop_id`` is required keyword (None=platform)."""
    payments = await count_pending_payments(session, shop_id=shop_id)
    tickets = await count_open_tickets(session, shop_id=shop_id)
    cancellations = await operator_queues.count_open_cancellations(session, shop_id=shop_id)
    deliveries = await operator_queues.count_delivery_queue(session, shop_id=shop_id)
    return PendingCounts(
        payments=payments, tickets=tickets, cancellations=cancellations, deliveries=deliveries
    )


async def platform_pending_counts(session: AsyncSession) -> PendingCounts:
    """The platform's queue badges; a failed count shows no badge instead of breaking the menu."""
    try:
        return await pending_counts(session, shop_id=None)
    except SQLAlchemyError:
        await rollback_quiet(session)
        logger.warning("platform pending counts failed", exc_info=True)
        return PendingCounts()


def badge_suffix(count: int) -> str:
    """`` (۳)`` when count > 0; empty otherwise."""
    n = int(count or 0)
    if n <= 0:
        return ""
    return f" ({to_fa_digits(n)})"


def with_badge(label: str, count: int) -> str:
    return f"{label}{badge_suffix(count)}"


def format_queue_summary(counts: PendingCounts) -> str | None:
    """One-line Persian summary for hub body text, or None when queue is empty."""
    if counts.total <= 0:
        return None
    parts = [
        f"رسید {to_fa_digits(counts.payments)}",
        f"تیکت {to_fa_digits(counts.tickets)}",
        f"لغو {to_fa_digits(counts.cancellations)}",
    ]
    if counts.deliveries:
        parts.append(f"تحویل ناموفق {to_fa_digits(counts.deliveries)}")
    return "⏳ صف: " + " · ".join(parts)
