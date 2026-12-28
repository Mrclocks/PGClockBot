"""Give a sub-representative its volume and users, change them, or take back what it has not sold.

One path for the web panel and the bot. The caller authorizes and names the child; the parent is
read from the child's own record. The panel is read before the locks, the split is decided and
committed under them (parent first, then child, the order every sale uses), and the panel limits
follow (``representative_limits``). A panel that does not answer afterwards only delays them.
A PAYG parent buys the volume it gives (``prepaid_shares``), so its shares only grow.

A share has a fixed part and, below a representative with a package, a part for the present period only
(``PgAdminSubscription.carried_gb``), which goes back when the representative's renewal empties the counters.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services.billing import BILLING_MODE_FIXED, GB, is_payg
from app.services.billing_mode import BillingModeChangeError, apply_mode_fields, settle_usage_before_leaving
from app.services.db_safe import rollback_quiet
from app.services.hand_added import NONE_ADDED, HandAdded, read_hand_added, with_added
from app.services.numbers import to_fa_digits
from app.services.org_principals import DEPTH_TWO
from app.services.pg_quota import extract_admin_capacity
from app.services.pg_read_cache import uncached_reads
from app.services.prepaid_shares import Purchase, alert_parent_credit, buy_share, paid_gb_of
from app.services.representative_limits import push_family_limits
from app.services.representative_shares import (
    KEPT_BY_PARENT,
    NOTHING,
    Share,
    ShareError,
    mark_limits_changed,
    shares_passed_on,
    total_of,
)
from app.services.volume_allocation import lock_reseller_profile, sum_open_holds
from app.services.volume_count import PanelUserLimit, customers_left_bytes, list_panel_users_for_admin

MAX_GB = 1_000_000
MAX_USERS = 1_000_000

NOT_A_CHILD = "زیرمجموعه یافت نشد"
PANEL_UNREADABLE = "مصرف فعلی از پاسارگارد خوانده نشد؛ چیزی تغییر نکرد. کمی بعد دوباره تلاش کنید"
GB_REQUIRED = "حجم زیرمجموعه باید یک عدد از ۱ گیگ به بالا باشد"
PERIOD_GB_INVALID = "حجم این دوره باید عددی از صفر به بالا باشد"
USERS_INVALID = "تعداد کاربر زیرمجموعه نامعتبر است"
USERS_REQUIRED = "تعداد کاربر نمایندهٔ شما سقف دارد؛ برای زیرمجموعه هم تعداد کاربر تعیین کنید"
NO_PERIOD = "پلن شما دوره ندارد؛ حجم را در «حجم ثابت» بنویسید"
REFILL_WAITS = "مصرف دورهٔ قبل هنوز در پاسارگارد صفر نشده است؛ چند دقیقه بعد دوباره تلاش کنید"
NO_PACKAGE = "سقف این نماینده در ربات ثبت نشده است؛ مالک باید اول پلن نمایندگی او را ثبت کند"


@dataclass(frozen=True, slots=True)
class Family:
    """One sub-representative with the representative above it."""

    child_principal_id: int
    child_shop_id: int
    child_admin: str
    parent_shop_id: int
    parent_admin: str


@dataclass(frozen=True, slots=True)
class AdminUse:
    """What a panel admin has used and may use; a zero limit is unlimited."""

    used_gb: int
    users: int
    limit: Share
    used_bytes: int = 0
    # Volume and users added on the panel by hand, on top of what is recorded.
    added: HandAdded = NONE_ADDED
    customers: tuple[PanelUserLimit, ...] = ()
    # The database's clock before the first of these reads.
    read_at: datetime | None = None


    @property
    def sold_bytes(self) -> int:
        """What was used and what the customers may still use."""
        return self.used_bytes + sum(user.left_bytes for user in self.customers)


@dataclass(frozen=True, slots=True)
class Room:
    """What a parent can still pass on; ``None`` is unlimited on that axis."""

    gb: int | None
    users: int | None


@dataclass(frozen=True, slots=True)
class Portion:
    """A share as it is recorded: the fixed part, and the volume for this period only."""

    fixed: Share
    period_gb: int = 0

    @property
    def total(self) -> Share:
        return Share(gb=self.fixed.gb + self.period_gb, users=self.fixed.users)


def portion_of(sub: PgAdminSubscription | None) -> Portion:
    total = total_of(sub)
    period_gb = min(total.gb, max(0, int(sub.carried_gb or 0))) if sub is not None else 0
    return Portion(Share(gb=total.gb - period_gb, users=total.users), period_gb)


@dataclass(frozen=True, slots=True)
class ShareMoment:
    """What a change is decided from, read under the locks of both shops."""

    parent: ResellerProfile
    parent_sub: PgAdminSubscription | None
    child_sub: PgAdminSubscription | None
    child_use: AdminUse
    # The least the sub-representative must keep.
    needed: Share

    @property
    def current(self) -> Portion:
        return portion_of(self.child_sub)


@dataclass(frozen=True, slots=True)
class ShareResult:
    share: Share
    # False while the panel has not confirmed the new limits yet; the scheduler keeps trying.
    applied: bool


def _ceil_gb(value: int) -> int:
    return -(-max(0, int(value)) // int(GB))


async def load_family(session: AsyncSession, child_principal_id: int) -> Family:
    child = await session.get(OrgPrincipal, int(child_principal_id))
    if child is None or int(child.depth) != DEPTH_TWO or not child.reseller_profile_id or not child.parent_id:
        raise ShareError(NOT_A_CHILD)
    parent = await session.get(OrgPrincipal, int(child.parent_id))
    profile = await session.get(ResellerProfile, int(child.reseller_profile_id))
    above = await session.get(ResellerProfile, int(parent.reseller_profile_id or 0)) if parent is not None else None
    if profile is None or above is None or not profile.pg_admin_username or not above.pg_admin_username:
        raise ShareError(NOT_A_CHILD)
    return Family(
        child_principal_id=int(child.id), child_shop_id=int(profile.user_id), child_admin=str(profile.pg_admin_username),
        parent_shop_id=int(above.user_id), parent_admin=str(above.pg_admin_username),
    )


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


async def read_admin_use(
    session: AsyncSession, pg: Any, pg_username: str, *, with_customers: bool = True
) -> AdminUse:
    """Live use of one admin; an unreadable panel refuses the change instead of looking like «nothing used».

    The customers are read first: traffic between the two reads then counts twice for a moment, never too little.
    """
    try:
        read_at = await session.scalar(select(func.clock_timestamp()))
        added = await read_hand_added(session, pg, pg_username)
        with uncached_reads():
            customers = await list_panel_users_for_admin(pg, pg_username) if with_customers else []
            admin = await pg.get_admin(pg_username)
    except Exception as exc:
        raise ShareError(PANEL_UNREADABLE) from exc
    if not isinstance(admin, dict) or not admin:
        raise ShareError(PANEL_UNREADABLE)
    role = admin.get("role") if isinstance(admin.get("role"), dict) else None
    data_limit, max_users = extract_admin_capacity(admin, role)
    used_bytes = _count(admin.get("used_traffic"))
    return AdminUse(
        used_gb=_ceil_gb(used_bytes),
        users=_count(admin.get("total_users")) or _count(admin.get("users_count")),
        limit=Share(gb=_ceil_gb(data_limit), users=max_users), used_bytes=used_bytes,
        added=added, customers=tuple(customers), read_at=read_at,
    )


async def needed_by(session: AsyncSession, profile: ResellerProfile, use: AdminUse) -> Share:
    """The least this shop's own admin must keep: what it used and what its customers may still use.

    The panel stops an admin whose use reaches its limit, so one gigabyte above the use stays. A shop that
    may sell above its limit still cannot give away volume it sold: its customers would lose it.
    """
    needed_gb = use.used_gb + 1
    if not is_payg(profile):
        shop_id = int(profile.user_id)
        unused = await customers_left_bytes(session, shop_id, use.customers) + await sum_open_holds(
            session, shop_id, since=use.read_at
        )
        needed_gb = max(needed_gb, _ceil_gb(use.used_bytes + unused))
    return Share(gb=max(KEPT_BY_PARENT, needed_gb), users=max(KEPT_BY_PARENT, use.users))


async def _subscription(session: AsyncSession, pg_username: str) -> PgAdminSubscription | None:
    return await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == pg_username)
        .execution_options(populate_existing=True)
    )


def _payg_room(total: Share, live: Share, others: Share, needed: Share) -> Room:
    """A PAYG parent buys the volume; only a cap the owner recorded, or a user cap on the panel, limits it."""
    users_cap = total.users or live.users
    return Room(
        gb=max(0, total.gb - others.gb - needed.gb) if total.gb else None,
        users=max(0, users_cap - others.users - needed.users) if users_cap else None,
    )


def _free(total: int, live_limit: int, others: int, needed: int) -> int | None:
    if total <= 0:
        if live_limit > 0:
            raise ShareError(NO_PACKAGE)
        return None
    return max(0, total - others - needed)


async def parent_room(
    session: AsyncSession, parent: ResellerProfile, use: AdminUse, *, except_child: str | None = None,
    except_application: int | None = None,
) -> Room:
    """What the parent can pass on now (to ``except_child``, its present share counts as free).

    What open requests hold is not free, except for the request (``except_application``) being carried out.
    """
    from app.services.child_application_holds import held_for_applications  # the packages import this module

    uname = str(parent.pg_admin_username)
    total = with_added(total_of(await _subscription(session, uname)), use.added)
    others = await shares_passed_on(session, uname, except_child=except_child)
    held = (await held_for_applications(session, int(parent.user_id), except_id=except_application)).share
    others = Share(gb=others.gb + held.gb, users=others.users + held.users)
    needed = await needed_by(session, parent, use)
    if is_payg(parent):
        return _payg_room(total, use.limit, others, needed)
    return Room(
        gb=_free(total.gb, use.limit.gb, others.gb, needed.gb),
        users=_free(total.users, use.limit.users, others.users, needed.users),
    )


def checked_share(gb: object, users: object) -> Share:
    if isinstance(gb, bool) or not isinstance(gb, int) or not 1 <= gb <= MAX_GB:
        raise ShareError(GB_REQUIRED)
    if isinstance(users, bool) or not isinstance(users, int) or not 0 <= users <= MAX_USERS:
        raise ShareError(USERS_INVALID)
    return Share(gb=gb, users=users)


def assert_fits_room(share: Share, room: Room) -> None:
    if room.gb is not None and share.gb > room.gb:
        raise ShareError(to_fa_digits(f"حجم آزاد برای این زیرمجموعه {room.gb} گیگ است"))
    if room.users is None:
        return
    if share.users == 0:
        raise ShareError(USERS_REQUIRED)
    if share.users > room.users:
        raise ShareError(to_fa_digits(f"تعداد کاربر آزاد برای این زیرمجموعه {room.users} کاربر است"))


def _less(needed: Share, added: HandAdded) -> Share:
    """What the share itself must still cover next to the volume and users added by hand."""
    extra = added.share
    return Share(gb=max(KEPT_BY_PARENT, needed.gb - extra.gb), users=max(KEPT_BY_PARENT, needed.users - extra.users))


def _assert_child_keeps_enough(new: Share, needed: Share, current: Share) -> None:
    if new.gb < needed.gb and (new.gb < current.gb or not current.gb):
        raise ShareError(to_fa_digits(f"این زیرمجموعه {needed.gb} گیگ را فروخته یا مصرف کرده است؛ کمتر از آن نمی‌شود"))
    if new.users and new.users < needed.users and (new.users < current.users or not current.users):
        raise ShareError(to_fa_digits(f"این زیرمجموعه {needed.users} کاربر دارد؛ کمتر از آن نمی‌شود"))


async def write_share(
    session: AsyncSession, child: ResellerProfile, parent_admin: str, share: Share, *, period_gb: int = 0
) -> PgAdminSubscription:
    """Save the share as the child's own subscription and flag both admins' limits (the caller commits)."""
    uname = str(child.pg_admin_username)
    sub = await _subscription(session, uname)
    if sub is None:
        sub = PgAdminSubscription(pg_username=uname)
        session.add(sub)
    sub.base_gb, sub.base_users = share.gb, share.users
    sub.extra_gb_purchased = sub.extra_users_purchased = 0
    sub.carried_gb = period_gb
    child.shares_parent_package = True
    if is_payg(child):
        # A sub-representative with a share is not billed per use any more.
        apply_mode_fields(child, BILLING_MODE_FIXED)
        child.child_plan_id = None
    await session.flush()
    await mark_limits_changed(session, parent_admin, uname)
    return sub


ShareChoice = Callable[[ShareMoment], Portion]
# Writes the rest of a change into its transaction, before the commit.
ShareFinish = Callable[[AsyncSession, PgAdminSubscription], Awaitable[None]]


async def _settle_child_usage(session: AsyncSession, child_shop_id: int) -> None:
    """A sub-representative that paid per use pays what it used before it gets a share."""
    child = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(child_shop_id)))
    if child is None:
        return
    try:
        await settle_usage_before_leaving(session, child)
    except BillingModeChangeError as exc:
        raise ShareError(str(exc)) from exc


def _assert_period_part(moment: ShareMoment, wanted: Portion) -> None:
    if wanted.period_gb <= moment.current.period_gb:
        return
    if is_payg(moment.parent):
        raise ShareError(NO_PERIOD)
    if moment.child_sub is not None and moment.child_sub.refill_pending:
        raise ShareError(REFILL_WAITS)


@dataclass(frozen=True, slots=True)
class DecidedShare:
    """A checked change, read and decided under the locks of both shops; nothing is written yet."""

    child: ResellerProfile
    moment: ShareMoment
    portion: Portion
    # What of its present share the parent's package already gives away.
    carved: Share
    paid_gb: int


async def _decide(
    session: AsyncSession, family: Family, choose: ShareChoice, parent_use: AdminUse, child_use: AdminUse,
    application_id: int | None,
) -> DecidedShare:
    parent = await lock_reseller_profile(session, family.parent_shop_id)
    child = await lock_reseller_profile(session, family.child_shop_id)
    if parent is None or child is None:
        raise ShareError(NOT_A_CHILD)
    moment = ShareMoment(
        parent=parent, parent_sub=await _subscription(session, family.parent_admin),
        child_sub=await _subscription(session, family.child_admin), child_use=child_use,
        needed=_less(await needed_by(session, child, child_use), child_use.added),
    )
    portion = choose(moment)
    _assert_period_part(moment, portion)
    share, current = portion.total, moment.current.total
    _assert_child_keeps_enough(share, moment.needed, current)
    # A volume from before shares existed was never taken out of the parent's package.
    carved = current if child.shares_parent_package else NOTHING
    if share.gb > carved.gb or share.users > carved.users or not carved.users:
        assert_fits_room(share, await parent_room(
            session, parent, parent_use, except_child=family.child_admin, except_application=application_id
        ))
    paid_gb = await paid_gb_of(session, child, current, used_gb=child_use.used_gb, sold_bytes=child_use.sold_bytes)
    return DecidedShare(child, moment, portion, carved, paid_gb)


async def look_ahead(
    session: AsyncSession, family: Family, choose: ShareChoice, pg: Any, *, application_id: int | None = None
) -> DecidedShare:
    """What ``change_portion`` would decide now, or its refusal. The locks stay until the caller commits."""
    parent_use = await read_admin_use(session, pg, family.parent_admin)
    child_use = await read_admin_use(session, pg, family.child_admin)
    return await _decide(session, family, choose, parent_use, child_use, application_id)


async def change_portion(
    session: AsyncSession, family: Family, choose: ShareChoice, pg: Any, purchase: Purchase,
    *, finish: ShareFinish | None = None, application_id: int | None = None,
) -> ShareResult:
    """Decide the share under the locks and commit it, with what ``finish`` adds, in one transaction."""
    await _settle_child_usage(session, family.child_shop_id)
    parent_use = await read_admin_use(session, pg, family.parent_admin)
    child_use = await read_admin_use(session, pg, family.child_admin)
    try:
        decided = await _decide(session, family, choose, parent_use, child_use, application_id)
        child, portion, before = decided.child, decided.portion, decided.moment.current
        was_suspended = is_payg(child) and child.billing_suspended_at is not None
        share = portion.total
        charge = await buy_share(
            session, decided.moment.parent, family.child_admin, gb=share.gb, paid_gb=decided.paid_gb, purchase=purchase
        )
        sub = decided.moment.child_sub
        if sub is None or decided.carved != before.total or portion != before or is_payg(child):
            sub = await write_share(session, child, family.parent_admin, portion.fixed, period_gb=portion.period_gb)
        if finish is not None:
            await finish(session, sub)
        await session.commit()
    except ShareError:
        await rollback_quiet(session)
        raise
    if was_suspended:
        # Deferred: the PAYG suspension pulls in the bot layer at import time.
        from app.services.billing_suspend import restore_payg_reseller

        await restore_payg_reseller(session, child, commit=True, force=True)
    if charge is not None:
        await alert_parent_credit(session, family.parent_shop_id)
    added = {family.parent_admin: parent_use.added, family.child_admin: child_use.added}
    return ShareResult(share, applied=await push_family_limits(session, family.parent_admin, pg, added=added))


def checked_period_gb(gb: object) -> int | None:
    """None leaves the volume for this period as it is."""
    if gb is None:
        return None
    if isinstance(gb, bool) or not isinstance(gb, int) or not 0 <= gb <= MAX_GB:
        raise ShareError(PERIOD_GB_INVALID)
    return gb


async def set_child_share(
    session: AsyncSession, family: Family, *, gb: object, users: object, pg: Any, purchase: Purchase = Purchase(),
    period_gb: object = None,
) -> ShareResult:
    """Set what the sub-representative may use; refused when the parent has no room or the child sold more.

    ``gb`` is the fixed part and ``period_gb`` what it has on top until the parent's next renewal.
    """
    wanted, period = checked_share(gb, users), checked_period_gb(period_gb)

    def choose(moment: ShareMoment) -> Portion:
        return Portion(wanted, moment.current.period_gb if period is None else period)

    return await change_portion(session, family, choose, pg, purchase)


async def take_back_unsold(
    session: AsyncSession, family: Family, *, pg: Any, purchase: Purchase = Purchase()
) -> ShareResult:
    """Lower the share to what the sub-representative sold and used; the rest returns to the parent."""

    def least(moment: ShareMoment) -> Portion:
        current, needed = moment.current, moment.needed
        if not current.total.gb:
            raise ShareError("برای این زیرمجموعه هنوز حجمی تعیین نشده است")
        kept_gb = min(current.total.gb, needed.gb)
        fixed_gb = min(current.fixed.gb, kept_gb)
        return Portion(Share(gb=fixed_gb, users=min(current.fixed.users, needed.users)), kept_gb - fixed_gb)

    return await change_portion(session, family, least, pg, purchase)
