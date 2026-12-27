"""Forgive the usage no billing run could collect, so a representative's next top-up is not taken by old traffic.

The owner sees an amount and confirms that amount: forgiving moves the billing watermark over exactly the traffic
that was shown, and only while no billing run moved it since. The ledger keeps a zero-amount row of who did it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerBillingTransaction, ResellerProfile
from app.services.billing import (
    get_traffic_source,
    is_payg,
    is_receiving_customers,
    payg_available_balance,
    unbilled_usage_cost,
)
from app.services.billing_suspend import send_reseller_notice
from app.services.formatting import format_bytes, format_toman
from app.services.numbers import to_fa_digits
from app.services.pasarguard import PasarGuardError
from app.services.usage_rates import forget_paid_marks, rate_marks

logger = logging.getLogger(__name__)

KIND_FORGIVEN = "forgiven"
NOTHING_OWED = "مصرف کسرنشده‌ای برای بخشیدن نیست"
CHANGED = "مصرف کسرنشده عوض شده است؛ مبلغ تازه را ببینید و دوباره تأیید کنید"
PANEL_DOWN = "پاسارگارد جواب نداد؛ کمی بعد دوباره تلاش کنید"
MOVING = "کاربران یک زیرنمایندهٔ بسته‌شده در حال انتقال به این نماینده‌اند؛ کمی بعد دوباره تلاش کنید"


@dataclass(frozen=True, slots=True)
class Unbilled:
    """Traffic between two values of the panel counter that nobody paid for, and its price."""

    start: int
    end: int
    cost: int

    @property
    def traffic(self) -> int:
        return self.end - self.start

    @property
    def text(self) -> str:
        return f"{to_fa_digits(format_bytes(self.traffic))} به ارزش {format_toman(self.cost)}"


async def panel_counter(pg: Any, admin_username: str | None) -> int | None:
    """What the shop's PasarGuard admin used in its lifetime; ``None`` when the panel does not say."""
    name = str(admin_username or "").strip()
    if not name:
        return None
    try:
        _gate, admin = await pg.get_admin_gate(name)
    except (PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.warning("usage counter of a representative could not be read", exc_info=True)
        return None
    return get_traffic_source().extract_bytes(admin) if isinstance(admin, dict) else None


async def unbilled_usage(session: AsyncSession, profile: ResellerProfile, used: int | None) -> Unbilled | None:
    """What is still owed for use up to ``used``; ``None`` when nothing worth a toman is."""
    start = int(profile.billing_watermark_bytes or 0)
    if used is None or used <= start:
        return None
    cost = await unbilled_usage_cost(session, profile, used)
    return Unbilled(start, used, cost) if cost > 0 else None


async def forgive_usage(
    session: AsyncSession, profile: ResellerProfile, pg: Any, *, start: int, end: int, actor: str
) -> Unbilled:
    """Forgive the traffic the owner saw. Raises ``ValueError`` (safe to show); never forgives anything else."""
    shop_id = int(profile.user_id)
    if not is_payg(profile):
        raise ValueError(NOTHING_OWED)
    if await is_receiving_customers(session, shop_id):
        raise ValueError(MOVING)
    admin_username = profile.pg_admin_username
    await session.commit()
    used = await panel_counter(pg, admin_username)
    if used is None:
        raise ValueError(PANEL_DOWN)
    await session.refresh(profile)
    if not int(profile.billing_watermark_bytes or 0) == start < end <= used:
        raise ValueError(CHANGED)
    owed = await unbilled_usage(session, profile, end)
    if owed is None:
        raise ValueError(NOTHING_OWED)
    await _record(session, profile, owed, actor=actor)
    await send_reseller_notice(session, shop_id, f"🎁 مصرف کسرنشدهٔ شما بخشیده شد: <b>{owed.text}</b>")
    return owed


async def _record(session: AsyncSession, profile: ResellerProfile, owed: Unbilled, *, actor: str) -> None:
    """Move the watermark and write the row in one transaction, unless a billing run came first."""
    shop_id = int(profile.user_id)
    claimed = await session.execute(
        update(ResellerProfile)
        .where(ResellerProfile.user_id == shop_id, ResellerProfile.billing_watermark_bytes == owed.start)
        .values(billing_watermark_bytes=owed.end)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        await session.rollback()
        raise ValueError(CHANGED)
    session.add(ResellerBillingTransaction(
        reseller_user_id=shop_id, kind=KIND_FORGIVEN, amount=0, bytes_delta=owed.traffic, watermark_after=owed.end,
        balance_after=await payg_available_balance(session, profile),
        idempotency_key=f"forgiven:{shop_id}:{owed.start}:{owed.end}", note=owed.text[:255], created_by=actor[:128],
    ))
    await forget_paid_marks(session, await rate_marks(session, shop_id), watermark=owed.end)
    await session.commit()
    await session.refresh(profile)
