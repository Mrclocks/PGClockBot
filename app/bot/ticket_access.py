"""Who the person pressing a ticket button is for that ticket: its shop's staff, its customer, or nobody."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import is_platform_admin
from app.db.models import BotUser, Ticket
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm

STAFF = "staff"
OWNER = "owner"


async def ticket_actor_role(
    session: AsyncSession,
    db_user: BotUser,
    ticket: Ticket,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> str | None:
    """Return 'staff' | 'owner' | None for this ticket."""
    shop_rid = getattr(ticket, "reseller_id", None)
    if is_platform_admin(db_user) and not is_reseller_bot:
        # Platform staff may only handle platform tickets — never shop tickets
        if shop_rid:
            return None
        return STAFF
    if ticket.user_id == db_user.id:
        return OWNER
    owner_id, profile = await load_reseller_actor(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not owner_id or not profile or not has_bot_perm(profile, "tickets"):
        return None
    if shop_rid is not None and int(shop_rid) == int(owner_id):
        return STAFF
    return None
