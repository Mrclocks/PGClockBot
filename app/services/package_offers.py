"""What moving up to a larger package costs while the current period still runs.

Two ways, both priced here and nowhere else:

* ``difference``: the end date and the usage stay, only the capacity grows. The price is what the larger
  package costs above the current one, times the periods still ahead when more than one is left.
* ``fresh``: a new period starts now. The unused rest of the current one is taken off the price, by the
  smaller of the time left and the volume left, and nothing else is carried.

Amounts only change when a day passes or a whole percent is used, so the price a page shows is the price
that is charged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.formatting import format_number
from app.services.hand_added import HandAdded, with_added
from app.services.numbers import to_fa_digits
from app.services.package_changes import WAY_DIFFERENCE, WAY_FRESH
from app.services.pg_admin_subscription import (
    EXTRA_KINDS,
    STATUS_ACTIVE,
    compute_renew_invoice,
    lifts_limit,
    plan_keeps_extra,
    renew_base_amount,
)
from app.services.pg_quota import _as_int
from app.services.representative_shares import child_admins_of, total_of
from app.services.volume_allocation import committed_by_shop

WAYS = (WAY_DIFFERENCE, WAY_FRESH)
_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class UpgradeOffer:
    way: str
    amount: int
    # ``fresh`` only: what the rest of the current period is worth.
    credit: int = 0
    # Part of ``amount``: the difference of the entry fees, when the package asks for it.
    entry: int = 0
    days_left: int = 0
    # ``difference`` only: more than one period is ahead, so the price covers all of it.
    is_scaled: bool = False
    # Bought volume or users that the new package makes pointless, or that a new period clears.
    drops_extras: bool = False

    @property
    def title(self) -> str:
        return "ارتقا تا پایان همین دوره" if self.way == WAY_DIFFERENCE else "شروع دورهٔ تازه از امروز"

    @property
    def explanation(self) -> str:
        """What is paid for and what happens, the same words on every screen."""
        if self.way == WAY_DIFFERENCE:
            parts = ["فقط ظرفیت عوض می‌شود؛ تاریخ پایان و مصرف همان می‌ماند."]
            if self.is_scaled:
                parts.append(f"مبلغ برای همهٔ {self.days_left} روز مانده است.")
        else:
            parts = [f"مصرف بسته صفر می‌شود و زمان و حجم مانده منتقل نمی‌شود؛ {format_number(self.credit)} تومان بابت آن کم شده است."]
        if self.entry:
            parts.append(f"{format_number(self.entry)} تومان آن تفاوت هزینهٔ ورود است.")
        if self.drops_extras:
            parts.append("ظرفیت اضافهٔ خریداری‌شده پاک می‌شود و پولش برنمی‌گردد.")
        return to_fa_digits(" ".join(parts))


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _duration(plan: ResellerPlan) -> int:
    return max(0, int(plan.duration_days or 0))


def _time_left(sub: PgAdminSubscription, now: datetime) -> timedelta | None:
    """None without an end date; zero once it passed."""
    return max(timedelta(0), _aware(sub.expires_at) - now) if sub.expires_at else None


def _bought(sub: PgAdminSubscription, kind: str) -> int:
    return int(getattr(sub, f"extra_{kind}_purchased") or 0)


def _entry_fee(plan: ResellerPlan) -> int:
    return max(0, int(plan.price or 0) - renew_base_amount(plan))


def _entry_difference(current: ResellerPlan, target: ResellerPlan) -> int:
    return max(0, _entry_fee(target) - _entry_fee(current)) if target.charge_entry_on_upgrade else 0


def period_is_running(sub: PgAdminSubscription, now: datetime) -> bool:
    return sub.access_status == STATUS_ACTIVE and _time_left(sub, now) != timedelta(0)


def _is_running(current: ResellerPlan | None, sub: PgAdminSubscription | None, now: datetime) -> bool:
    if current is None or sub is None or (sub.plan_id and int(sub.plan_id) != int(current.id)):
        return False
    return period_is_running(sub, now)


def _difference_offer(
    current: ResellerPlan, target: ResellerPlan, sub: PgAdminSubscription, now: datetime, *, may_be_free: bool = False
) -> UpgradeOffer | None:
    duration, left = _duration(current), _time_left(sub, now)
    if duration != _duration(target) or bool(duration) != (left is not None):
        return None
    held = renew_base_amount(current)
    if sub.period_price is not None:
        # A price raised since the period began was never paid.
        held = min(held, max(0, int(sub.period_price)))
    difference = renew_base_amount(target) - held
    if difference <= 0 and not may_be_free:
        return None
    difference = max(0, difference)
    days = -(-left // _DAY) if left is not None else 0
    entry = _entry_difference(current, target)
    is_scaled = days > duration and difference > 0
    price = -(-difference * days // duration) if is_scaled else difference
    return UpgradeOffer(
        WAY_DIFFERENCE, price + entry, entry=entry, days_left=days, is_scaled=is_scaled,
        drops_extras=any(_bought(sub, kind) and lifts_limit(target, kind) for kind in EXTRA_KINDS),
    )


def may_start_fresh(current: ResellerPlan | None, sub: PgAdminSubscription | None, now: datetime) -> bool:
    """Whether this period has a recorded price and at most one period is ahead."""
    if not _is_running(current, sub, now) or not sub.period_paid:
        return False
    left, duration = _time_left(sub, now), _duration(current)
    return left is not None and duration > 0 and left <= duration * _DAY


def _fresh_offer(
    current: ResellerPlan, target: ResellerPlan, sub: PgAdminSubscription, now: datetime, unused: int
) -> UpgradeOffer | None:
    if not _duration(target) or renew_base_amount(target) <= renew_base_amount(current):
        return None
    duration, days = _duration(current), _time_left(sub, now) // _DAY
    paid = min(int(sub.period_paid), renew_base_amount(current))
    credit = min(paid * days // duration, paid * unused // 100)
    entry = _entry_difference(current, target)
    amount = int(compute_renew_invoice(target, sub, moving=True)["total"]) + entry - credit
    if amount <= 0:
        return None
    return UpgradeOffer(
        WAY_FRESH, amount, credit=credit, entry=entry, days_left=days, drops_extras=any(
            _bought(sub, kind) and (lifts_limit(target, kind) or not plan_keeps_extra(target, kind)) for kind in EXTRA_KINDS
        ),
    )


def upgrade_offers(
    current: ResellerPlan | None, target: ResellerPlan, sub: PgAdminSubscription | None, now: datetime,
    *, unused_percent: int | None,
) -> tuple[UpgradeOffer, ...]:
    """The ways to move up to ``target`` now. The caller has checked that it is a larger, allowed package.

    ``unused_percent`` is None when the volume left is not known; then only the difference is offered.
    """
    if not _is_running(current, sub, now):
        return ()
    offers = [_difference_offer(current, target, sub, now)]
    if unused_percent is not None and may_start_fresh(current, sub, now):
        offers.append(_fresh_offer(current, target, sub, now, unused_percent))
    return tuple(offer for offer in offers if offer is not None)


def owner_offers(
    current: ResellerPlan | None, target: ResellerPlan, sub: PgAdminSubscription | None, now: datetime,
    *, unused_percent: int | None,
) -> tuple[UpgradeOffer, ...]:
    """The ways the platform owner may move a representative to any package before its period ends.

    A package that is not dearer costs nothing for the rest of the period, and nothing is given back.
    """
    if not _is_running(current, sub, now):
        return ()
    offers = [_difference_offer(current, target, sub, now, may_be_free=True)]
    if unused_percent is not None and may_start_fresh(current, sub, now):
        offers.append(_fresh_offer(current, target, sub, now, unused_percent))
    return tuple(offer for offer in offers if offer is not None)


async def _spent_by_children(session: AsyncSession, parent: str) -> int | None:
    """Bytes the sub-representatives used or sold in this period; None when the panel does not answer."""
    names = await child_admins_of(session, parent)
    if not names:
        return 0
    from app.services.pasarguard import PasarGuardError, get_pg  # the HTTP stack is not needed to price a move

    try:
        admins = {str(admin.get("username")): admin for admin in await get_pg().get_admins()}
    except PasarGuardError:
        return None
    if any(name not in admins for name in names):
        return None
    shops = dict((await session.execute(
        select(ResellerProfile.pg_admin_username, ResellerProfile.user_id)
        .where(ResellerProfile.pg_admin_username.in_(names))
    )).all())
    sold = await committed_by_shop(session, [int(shop_id) for shop_id in shops.values()])
    return sum(
        max(_as_int(admins[name].get("used_traffic")) or 0, int(sold.get(shops.get(name)) or 0)) for name in names
    )


async def unused_percent(
    session: AsyncSession, sub: PgAdminSubscription, used_bytes: int, added: HandAdded
) -> int | None:
    """Whole percent of the family's volume that is neither used nor sold; None when it cannot be told."""
    total = with_added(total_of(sub), added).gb * int(GB)
    if total <= 0:
        return 100
    of_children = await _spent_by_children(session, str(sub.pg_username))
    if of_children is None:
        return None
    shop_id = await session.scalar(
        select(ResellerProfile.user_id).where(ResellerProfile.pg_admin_username == sub.pg_username).limit(1)
    )
    sold = (await committed_by_shop(session, [int(shop_id)])).get(int(shop_id)) if shop_id else 0
    spent = max(int(used_bytes), int(sold or 0)) + of_children
    return max(0, 100 * (total - spent) // total)
