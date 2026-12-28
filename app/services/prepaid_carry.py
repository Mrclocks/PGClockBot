"""Volume a usage-billed representative already paid for, kept when it moves to a fixed package.

Its sub-representatives' shares were bought per gigabyte (``prepaid_shares``). A package has to hold the
shares of the family, so without this the representative would lose that much of what the package sells.
The volume goes on top of the first package only: from its renewal on, the shares are part of the
package like those of every other family.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerProfile
from app.services.billing import is_payg
from app.services.representative_shares import shares_passed_on


async def remember_prepaid_volume(session: AsyncSession, profile: ResellerProfile) -> None:
    """Record what the family holds while ``profile`` is still billed per use; the caller commits."""
    uname = (profile.pg_admin_username or "").strip()
    if not uname or not is_payg(profile):
        return
    held = (await shares_passed_on(session, uname)).gb
    sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == uname))
    if sub is None and held:
        sub = PgAdminSubscription(pg_username=uname)
        session.add(sub)
    if sub is not None:
        sub.prepaid_gb = held
        await session.flush()


async def prepaid_volume(session: AsyncSession, sub: PgAdminSubscription) -> int:
    """Gigabytes the next package gets on top; never more than the family still holds."""
    prepaid = max(0, int(sub.prepaid_gb or 0))
    return min(prepaid, (await shares_passed_on(session, sub.pg_username)).gb) if prepaid else 0


async def take_prepaid_volume(session: AsyncSession, sub: PgAdminSubscription) -> None:
    """Put the prepaid volume on top of the package just recorded; an unlimited package needs none."""
    volume = await prepaid_volume(session, sub)
    if volume and int(sub.base_gb or 0) > 0:
        sub.carried_gb = int(sub.carried_gb or 0) + volume
    sub.prepaid_gb = 0
