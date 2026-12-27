"""How long a usage-billed representative's balance lasts at its recent spending, and the warning before it ends."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerBillingTransaction, ResellerProfile
from app.services.numbers import to_fa_digits
from app.services.payg_settings import PAYG_NOTICE_DEFAULTS, WARN_HOURS, WARN_HOURS_CHOICES
from app.services.users import get_setting

# The last call, on top of the chosen one.
LAST_WARN_HOURS = 3
# The balance must last this much longer than the level warned at before the same level warns again.
REARM_FACTOR = 1.5
WINDOW = timedelta(hours=24)
# Spending seen for less than this says nothing about the hours ahead.
SHORTEST_SPAN_HOURS = 3.0
HOURS_SHOWN_UP_TO = 72
KIND_USAGE = "usage"


@dataclass(frozen=True, slots=True)
class Runway:
    """Average usage cost of one hour, in toman, and how long the balance pays for it."""

    per_hour: float
    hours_left: float

    @property
    def text(self) -> str:
        return time_left_text(self.hours_left)


def time_left_text(hours: float) -> str:
    if hours < 1:
        return "کمتر از یک ساعت"
    if hours <= HOURS_SHOWN_UP_TO:
        return f"حدود {to_fa_digits(int(hours))} ساعت"
    return f"حدود {to_fa_digits(int(hours // 24))} روز"


async def usage_per_hour(session: AsyncSession, shop_id: int, *, now: datetime | None = None) -> float | None:
    """Average usage cost per hour over the last day; ``None`` while there is too little to go by."""
    tx = ResellerBillingTransaction
    until = now or datetime.now(timezone.utc)
    since = until - WINDOW
    mine = (tx.reseller_user_id == int(shop_id), tx.kind == KIND_USAGE)
    spent, first = (await session.execute(
        select(func.coalesce(func.sum(-tx.amount), 0), func.min(tx.created_at)).where(*mine, tx.created_at > since)
    )).one()
    if int(spent) <= 0 or first is None:
        return None
    # A representative that began within the window is averaged over the hours it has been using.
    began_before = await session.scalar(select(tx.id).where(*mine, tx.created_at <= since).limit(1))
    hours = WINDOW.total_seconds() / 3600 if began_before else (until - first).total_seconds() / 3600
    return None if hours < SHORTEST_SPAN_HOURS else int(spent) / hours


async def runway_of(
    session: AsyncSession, shop_id: int, balance: int, *, now: datetime | None = None
) -> Runway | None:
    """``None`` when nothing was used lately or there is nothing left to last."""
    per_hour = await usage_per_hour(session, shop_id, now=now)
    if per_hour is None or int(balance) <= 0:
        return None
    return Runway(per_hour, int(balance) / per_hour)


async def warn_levels(session: AsyncSession) -> tuple[int, ...]:
    """The hours at which a warning goes out; empty when the owner turned it off."""
    default = PAYG_NOTICE_DEFAULTS[WARN_HOURS]
    raw = await get_setting(session, WARN_HOURS, default)
    chosen = int(raw if raw in dict(WARN_HOURS_CHOICES) else default)
    return (chosen, LAST_WARN_HOURS) if chosen else ()


async def claim_runway_warning(
    session: AsyncSession, profile: ResellerProfile, runway: Runway | None, levels: tuple[int, ...]
) -> bool:
    """Record the deepest level reached; ``True`` only for the call that must warn about it. Commits."""
    hours = runway.hours_left if runway is not None else None
    reached = [level for level in levels if hours is not None and hours <= level]
    band = min(reached) if reached else None
    seen = profile.billing_warned_hours
    is_deeper = band is not None and (seen is None or band < seen)
    is_recovered = seen is not None and not is_deeper and (hours is None or hours > seen * REARM_FACTOR)
    if not is_deeper and not is_recovered:
        return False
    column = ResellerProfile.billing_warned_hours
    guard = or_(column.is_(None), column > band) if is_deeper else column == seen
    claimed = await session.execute(
        update(ResellerProfile).where(ResellerProfile.user_id == int(profile.user_id), guard)
        .values(billing_warned_hours=band).execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(profile)
    return is_deeper and claimed.rowcount == 1
