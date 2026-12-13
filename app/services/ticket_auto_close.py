"""Close answered tickets the customer left waiting longer than their desk allows.

A desk (the platform or a shop) turns this on with ``ticket_auto_close_days``. A ticket is due when
staff answered it last (status «answered») and nothing changed on it for that many days. Closing is
one conditional UPDATE per batch, so a ticket the customer answered meanwhile, or another run
already closed, is never touched; notices go out only after the commit.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerSetting, Setting, Ticket, TicketStatus
from app.services.ticket_rules import AUTO_CLOSE_DAYS_KEY, auto_close_days

# Tickets closed per run; the job runs again shortly, so a long backlog drains over a few runs.
BATCH_LIMIT = 100
# Upper bound on shops read per run; far above any real installation.
SHOP_LIMIT = 10_000
PLATFORM_KEY = 0
CLOSED_NOTICE = (
    "🔒 <b>تیکت #{ticket_id} بسته شد</b>\n"
    "{subject}\n"
    "چون چند روز پاسخی نرسید، این تیکت بسته شد. اگر هنوز مشکلی هست، تیکت تازه بسازید."
)


@dataclass(frozen=True, slots=True)
class ClosedTicket:
    ticket_id: int
    user_id: int
    shop_id: int | None
    subject: str


def closed_notice(ticket: ClosedTicket) -> str:
    return CLOSED_NOTICE.format(ticket_id=ticket.ticket_id, subject=html.escape(ticket.subject))


async def auto_close_cutoffs(session: AsyncSession, *, now: datetime) -> dict[int, datetime]:
    """For each desk with auto-close on (``PLATFORM_KEY`` = the platform), the latest idle time to close."""
    days: dict[int, int] = {}
    platform = auto_close_days(await session.scalar(select(Setting.value).where(Setting.key == AUTO_CLOSE_DAYS_KEY)))
    if platform:
        days[PLATFORM_KEY] = platform
    rows = await session.execute(
        select(ResellerSetting.reseller_user_id, ResellerSetting.value)
        .where(ResellerSetting.key == AUTO_CLOSE_DAYS_KEY)
        .limit(SHOP_LIMIT)
    )
    for shop_id, value in rows:
        if auto_close_days(value):
            days[int(shop_id)] = auto_close_days(value)
    return {shop: now - timedelta(days=value) for shop, value in days.items()}


async def close_idle_tickets(
    session: AsyncSession, cutoffs: dict[int, datetime], *, limit: int = BATCH_LIMIT
) -> list[ClosedTicket]:
    """Close up to ``limit`` due tickets and commit; the closed ones, oldest first."""
    if not cutoffs:
        return []
    shop_key = func.coalesce(Ticket.reseller_id, PLATFORM_KEY)
    due = (
        select(Ticket.id)
        .where(
            Ticket.status == TicketStatus.ANSWERED.value,
            shop_key.in_(list(cutoffs)),
            Ticket.updated_at <= case(cutoffs, value=shop_key),
        )
        .order_by(Ticket.updated_at, Ticket.id)
        .limit(limit)
    )
    rows = await session.execute(
        update(Ticket)
        # Re-checked here: a customer reply between the select and the update keeps the ticket open.
        .where(Ticket.id.in_(due.scalar_subquery()), Ticket.status == TicketStatus.ANSWERED.value)
        .values(status=TicketStatus.CLOSED.value)
        .returning(Ticket.id, Ticket.user_id, Ticket.reseller_id, Ticket.subject)
        .execution_options(synchronize_session=False)
    )
    closed = [
        ClosedTicket(int(tid), int(uid), int(rid) if rid else None, subject or "")
        for tid, uid, rid, subject in rows
    ]
    await session.commit()
    return sorted(closed, key=lambda item: item.ticket_id)
