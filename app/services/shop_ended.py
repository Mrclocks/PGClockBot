"""Tell a shop that is off because its subscription ran out from one the operator switched off.

Both turn ``ResellerProfile.is_active`` off, but only the first may still be renewed by its owner.
Reads rows only, so the access checks can import it without the subscription service.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerProfile
from app.services.account_hold_guard import shop_hold_open

STATUS_ACTIVE = "active"
STATUS_EXPIRED = "expired"
STATUS_REVOKED = "revoked"
SHOP_ENDED = (
    "⛔ اشتراک نمایندگی شما تمام شده است؛ پنل و سرویس مشتریان بسته‌اند.\n"
    "با تمدید، همه‌چیز خودکار برمی‌گردد."
)
SHOP_ENDED_WEB = "اشتراک نمایندگی شما تمام شده است؛ از ربات اصلی آن را تمدید کنید تا پنل دوباره باز شود."


def clock_is_due(sub: PgAdminSubscription) -> bool:
    if sub.access_status == STATUS_EXPIRED:
        return True
    expires = sub.expires_at
    if expires is None:
        return False
    # Stored timestamps are UTC; a naive value (from Python code or a test) is read as UTC.
    return (expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)) <= datetime.now(timezone.utc)


async def shop_has_ended(session: AsyncSession, profile: ResellerProfile) -> bool:
    """The shop is off only because its subscription ran out: renewing it opens it again."""
    if profile.is_active:
        return False
    uname = (profile.pg_admin_username or "").strip()
    if not uname:
        return False
    sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == uname))
    if sub is None or sub.access_status == STATUS_REVOKED or not clock_is_due(sub):
        return False
    # An owner's hold outlives the renewal, so the shop would pay and stay closed.
    return not await shop_hold_open(session, int(profile.user_id))


async def may_open_subscription(session: AsyncSession, profile: ResellerProfile) -> bool:
    """The owner may see and renew the subscription: the shop is on, or off only because it ended."""
    return bool(profile.is_active) or await shop_has_ended(session, profile)
