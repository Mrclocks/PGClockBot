"""A usage-billed representative's own cap: how much it may use from now on before its services stop.

The billing run counts what the shop's PasarGuard admin used since the cap was set. At ``WARN_PERCENT`` the
representative is warned once; at the cap the shop is cut the way an empty wallet cuts it (``billing_suspend``),
marked with its own reason. A top-up never lifts such a cut, and changing the cap never lifts one of an empty
wallet.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import BigInteger, cast, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.billing import is_billing_enabled, is_payg, shop_bills_usage
from app.services.billing_suspend import cut_shop_by_cap, return_from_cap, send_reseller_notice
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_bytes
from app.services.numbers import parse_int, to_fa_digits
from app.services.payg_cap_state import BYTES_PER_GB, NO_CAP, caps_enabled, is_cap_reached, is_cut_by_cap

logger = logging.getLogger(__name__)

WARN_PERCENT = 80
MAX_GB = 1_000_000
SUGGESTED_GB = (50, 100, 500, 1000)
CAP_OFF = "سقف مصرف برای نمایندگان روشن نیست"
NOT_BILLED = "سقف مصرف فقط برای نماینده‌ای است که به اندازهٔ مصرف پرداخت می‌کند"
BAD_GB = f"سقف را با عدد گیگ بنویسید، از ۱ تا {MAX_GB:,}"
RAISE_HINT = "برای ادامه، سقف را در «گزارش مصرف» عوض کنید یا بردارید."


@dataclass(frozen=True, slots=True)
class CapView:
    """The cap as every screen shows it; ``gb`` is None while there is none."""

    gb: int | None
    used: int
    is_cut: bool

    @property
    def percent(self) -> int:
        return min(100, self.used * 100 // (self.gb * BYTES_PER_GB)) if self.gb else 0

    @property
    def text(self) -> str:
        if not self.gb:
            return "ندارد"
        words = f"{format_bytes(self.used)} از {format_bytes(self.gb * BYTES_PER_GB)}"
        return to_fa_digits(f"{words} · پر شد" if self.is_cut else words)


async def _refusal(session: AsyncSession, profile: ResellerProfile) -> str | None:
    if not is_payg(profile) or not await shop_bills_usage(session, profile):
        return NOT_BILLED
    if not await caps_enabled(session) or not await is_billing_enabled(session):
        return CAP_OFF
    return None


async def cap_view(session: AsyncSession, profile: ResellerProfile) -> CapView | None:
    """The shop's cap, or None where a cap cannot be used."""
    if await _refusal(session, profile) is not None:
        return None
    return CapView(profile.usage_cap_gb, int(profile.usage_cap_used_bytes or 0), is_cut_by_cap(profile))


def checked_gb(typed: object) -> int:
    try:
        value = 0 if isinstance(typed, bool) else parse_int(str(typed or ""))
    except ValueError:
        value = 0
    if not 1 <= value <= MAX_GB:
        raise ValueError(to_fa_digits(BAD_GB))
    return value


async def _store(session: AsyncSession, profile: ResellerProfile, values: dict[str, object]) -> None:
    await session.execute(
        update(ResellerProfile).where(ResellerProfile.user_id == int(profile.user_id)).values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(profile)
    await return_from_cap(session, profile)


async def set_cap(session: AsyncSession, profile: ResellerProfile, gb: object) -> None:
    """Count a new cap from now on and bring back a shop the previous one stopped."""
    refusal = await _refusal(session, profile)
    if refusal is not None:
        raise ValueError(refusal)
    await _store(session, profile, {**NO_CAP, "usage_cap_gb": checked_gb(gb)})


async def clear_cap(session: AsyncSession, profile: ResellerProfile, *, by_owner: bool = False) -> bool:
    """Remove the cap; False when there was none. The representative hears of it when the owner did it."""
    if profile.usage_cap_gb is None and not is_cut_by_cap(profile):
        return False
    await _store(session, profile, dict(NO_CAP))
    if by_owner:
        await send_reseller_notice(session, int(profile.user_id), "ℹ️ مدیر سقف مصرف شما را برداشت.")
    return True


async def _count(session: AsyncSession, profile: ResellerProfile, used: int) -> bool:
    """Add what was used since the last run; False when another run or a new cap came first."""
    counter = profile.usage_cap_counter_bytes
    # The first run after the cap was set only notes the counter; a counter that fell was reset.
    added = 0 if counter is None else used - int(counter) if used >= int(counter) else used
    if counter is not None and used == int(counter):
        return True
    done = await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.id == int(profile.id),
            ResellerProfile.usage_cap_gb == profile.usage_cap_gb,
            ResellerProfile.usage_cap_used_bytes == int(profile.usage_cap_used_bytes or 0),
            ResellerProfile.usage_cap_counter_bytes.is_not_distinct_from(counter),
        )
        .values(usage_cap_counter_bytes=used, usage_cap_used_bytes=ResellerProfile.usage_cap_used_bytes + added)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(profile)
    return done.rowcount == 1


async def _claim_warning(session: AsyncSession, profile: ResellerProfile) -> bool:
    limit = cast(ResellerProfile.usage_cap_gb, BigInteger) * BYTES_PER_GB
    done = await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.id == int(profile.id), ResellerProfile.usage_cap_warned.is_(False),
            ResellerProfile.usage_cap_used_bytes * 100 >= limit * WARN_PERCENT,
        )
        .values(usage_cap_warned=True).execution_options(synchronize_session=False)
    )
    await session.commit()
    return done.rowcount == 1


async def _watch(session: AsyncSession, profile: ResellerProfile, used: int) -> None:
    if await _refusal(session, profile) is not None:
        # Not counted while the switch is off, so turning it on again never bills the time between.
        if profile.usage_cap_counter_bytes is not None or is_cut_by_cap(profile):
            profile.usage_cap_counter_bytes = None
            await session.commit()
            await return_from_cap(session, profile, was_switched_off=True)
        return
    if is_cut_by_cap(profile) and not is_cap_reached(profile):
        await return_from_cap(session, profile)
    if not profile.usage_cap_gb or not await _count(session, profile, used):
        return
    if is_cap_reached(profile):
        await cut_shop_by_cap(session, profile)
    elif await _claim_warning(session, profile):
        view = CapView(profile.usage_cap_gb, int(profile.usage_cap_used_bytes), False)
        await send_reseller_notice(session, int(profile.user_id), (
            "⚠️ <b>مصرف شما به سقف نزدیک است</b>\n\n"
            f"مصرف: <b>{view.text}</b>\nبا پر شدن سقف، سرویس‌های شما قطع می‌شوند. {RAISE_HINT}"
        ))


async def watch_usage_cap(session: AsyncSession, profile: ResellerProfile, used: int | None) -> None:
    """After a billing run: count, warn or cut. A failure here never stops the billing of other shops."""
    if used is None or (profile.usage_cap_gb is None and not is_cut_by_cap(profile)):
        return
    try:
        await _watch(session, profile, int(used))
    except Exception:
        logger.exception("usage cap check failed reseller=%s", profile.user_id)
        await rollback_quiet(session)
