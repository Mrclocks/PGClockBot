"""Move a representative up to a larger package in the middle of its period (prices: ``package_offers``).

Like a renewal: the subscription's generation is claimed, the wallet is charged and the new package is
committed in one transaction before the panel is called. A refusal of the panel undoes all of it; a lost
answer keeps it and warns, because the panel may already have the new limits.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import is_payg
from app.services.hand_added import hand_added_in, read_hand_added, with_added
from app.services.package_changes import record_change, undo_change
from app.services.package_offers import (
    WAY_DIFFERENCE,
    WAYS,
    UpgradeOffer,
    may_start_fresh,
    owner_offers,
    unused_percent,
    upgrade_offers,
)
from app.services.paid_order_mark import mark_order_applied, unmark_order_applied
from app.services.pg_admin_subscription import (
    EXTRA_GB,
    EXTRA_KINDS,
    RENEW_REFUSED,
    SHARE_IS_NOT_A_PACKAGE,
    FreshStart,
    _assert_owner_capacity_budget,
    _claim_renewal,
    _move_profile_to_plan,
    put_profile_back,
    _push_capacity,
    _RenewRefused,
    _RenewSnapshot,
    _undo_refused_renewal,
    get_or_create_subscription,
    lifts_limit,
    renew_base_amount,
    renew_subscription,
)
from app.services.representative_shares import (
    Share,
    assert_total_covers_shares,
    child_admins_of,
    parent_admin_of,
    total_of,
)
from app.services.reseller_package import (
    RELATION_UPGRADE,
    STALE_PAGE,
    USAGE_UNREADABLE,
    _assert_target_allowed,
    _is_off_by_hand,
    _pg_username,
    finish_package_change,
    package_relation,
    read_admin_usage,
    switch_blocker,
)
from app.services.representative_plan_settings import assert_may_change_plan
from app.services.reseller_shop_gates import assert_buys_from_the_platform, assert_shop_allows_renew
from app.services.switched_off import ADMIN_OFF
from app.services.volume_count import recount_now
from app.services.wallet import debit_wallet

UPGRADE_CLOSED = "این ارتقا دیگر ممکن نیست؛ صفحه را دوباره باز کنید"
PRICE_CHANGED = "مبلغ این ارتقا تغییر کرده است؛ صفحه را دوباره باز کنید"


def _raised_base(sub: PgAdminSubscription, target: ResellerPlan, kind: str) -> tuple[int, int]:
    """One kind's base and extra on the larger package; bought extras stay until the period ends."""
    if lifts_limit(target, kind):
        return 0, 0
    return int(getattr(target, f"included_{kind}")), int(getattr(sub, f"extra_{kind}_purchased") or 0)


def in_period_total(sub: PgAdminSubscription, target: ResellerPlan) -> Share:
    """The capacity (0 is unlimited) after moving to ``target`` inside the period, without what was added by hand."""
    (gb, more_gb), (users, more_users) = (_raised_base(sub, target, kind) for kind in EXTRA_KINDS)
    return Share(gb=gb + more_gb + int(sub.carried_gb or 0) if gb else 0, users=users + more_users)


def _raise_base(sub: PgAdminSubscription, target: ResellerPlan, paid: int) -> None:
    for kind in EXTRA_KINDS:
        base, extra = _raised_base(sub, target, kind)
        setattr(sub, f"base_{kind}", base)
        setattr(sub, f"extra_{kind}_purchased", extra)
    if lifts_limit(target, EXTRA_GB):
        sub.carried_gb = 0
    sub.plan_id = int(target.id)
    sub.period_price = renew_base_amount(target)
    if sub.period_paid is not None:
        sub.period_paid = int(sub.period_paid) + paid


async def raise_in_period(
    session: AsyncSession, *, sub: PgAdminSubscription, target: ResellerPlan, payer: BotUser | None, amount: int,
    order_id: int | None = None,
) -> list[str]:
    """Give ``target``'s capacity for the rest of the period; the clock and the usage stay. Returns warnings.

    ``payer`` is charged ``amount`` from the wallet; without one the paid order ``order_id`` collected it.
    """
    from app.services.pasarguard import get_pg

    uname = str(sub.pg_username)
    if await parent_admin_of(session, uname) is not None:
        raise ValueError(SHARE_IS_NOT_A_PACKAGE)
    added = await read_hand_added(session, get_pg(), uname)
    before = total_of(sub)
    await _claim_renewal(session, sub)
    after = in_period_total(sub, target)
    await _assert_owner_capacity_budget(
        session, target_pg_username=uname, next_total_gb=after.gb, next_total_users=after.users,
        previous_total_gb=before.gb, previous_total_users=before.users,
    )
    await assert_total_covers_shares(session, uname, with_added(after, added))
    if payer is not None and amount > 0:
        await debit_wallet(
            session, payer, amount, reason=f"reseller_upgrade:{uname}:g{sub.renew_generation}", commit=False,
        )
    await mark_order_applied(session, order_id)
    snapshot = _RenewSnapshot.of(sub)
    _raise_base(sub, target, amount)
    before_move = await _move_profile_to_plan(session, uname, int(target.id))
    change = await record_change(
        session, sub, from_plan_id=before_move.plan_id if before_move else snapshot.plan_id, target=target, way=WAY_DIFFERENCE, amount=amount,
    )
    await session.commit()

    warnings: list[str] = []
    lifted = frozenset(kind for kind in EXTRA_KINDS if lifts_limit(target, kind))
    try:
        await _push_capacity(session, sub, warnings, lifted=lifted, added=added)
    except _RenewRefused:
        await put_profile_back(session, uname, before_move)
        await undo_change(session, change)
        await unmark_order_applied(session, order_id)
        await _undo_refused_renewal(session, sub, snapshot, payer=payer, amount=amount)
        raise ValueError(RENEW_REFUSED) from None
    await session.commit()
    return warnings


async def current_offer(
    session: AsyncSession, *, profile: ResellerProfile, current: ResellerPlan | None, target: ResellerPlan,
    sub: PgAdminSubscription, way: str, by_owner: bool = False,
) -> UpgradeOffer:
    """The offer as it is now, with the volume counted again when its price depends on it."""
    now, unused = datetime.now(timezone.utc), None
    if way != WAY_DIFFERENCE and may_start_fresh(current, sub, now):
        usage = await read_admin_usage(str(sub.pg_username))
        if usage is None or not await recount_now(session, int(profile.user_id)):
            raise ValueError(USAGE_UNREADABLE)
        added = await hand_added_in(session, str(sub.pg_username), usage.limits)
        unused = await unused_percent(session, sub, usage.used_bytes, added)
    offers = (owner_offers if by_owner else upgrade_offers)(current, target, sub, now, unused_percent=unused)
    offer = next((one for one in offers if one.way == way), None)
    if offer is None:
        raise ValueError(UPGRADE_CLOSED)
    return offer


async def upgrade_package(
    session: AsyncSession,
    *,
    owner: BotUser,
    profile: ResellerProfile,
    plan_id: int,
    generation: int,
    way: str,
    agreed_amount: int | None = None,
    collected: int | None = None,
    order_id: int | None = None,
) -> dict:
    """Move up to ``plan_id`` once per shown page, from the wallet or with ``collected`` of the paid order ``order_id``.

    ``agreed_amount`` is the price the page showed: a higher one is refused, never charged. A paid order
    keeps its frozen amount.
    """
    await assert_buys_from_the_platform(session, profile)
    await assert_shop_allows_renew(session, profile)
    if is_payg(profile) or way not in WAYS or (collected is not None and way != WAY_DIFFERENCE):
        raise ValueError(UPGRADE_CLOSED)
    uname, profile_id = _pg_username(profile), int(profile.id)
    target = await session.get(ResellerPlan, int(plan_id))
    current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    if target is None or package_relation(current, target) != RELATION_UPGRADE:
        raise ValueError(UPGRADE_CLOSED)
    if blocked := switch_blocker(current, target):
        raise ValueError(blocked)
    sub = await get_or_create_subscription(session, uname)
    if int(sub.renew_generation or 0) != int(generation):
        raise ValueError(STALE_PAGE)
    if collected is None and _is_off_by_hand(sub, await read_admin_usage(uname)):
        raise ValueError(ADMIN_OFF)
    if collected is not None:
        amount, payer = int(collected), None
    else:
        await assert_may_change_plan(session, current=current, target=target, sub=sub, now=datetime.now(timezone.utc))
        offer = await current_offer(session, profile=profile, current=current, target=target, sub=sub, way=way)
        amount, payer = offer.amount, owner
        if agreed_amount is not None and amount > int(agreed_amount):
            raise ValueError(PRICE_CHANGED)
    if way == WAY_DIFFERENCE:
        warnings = await raise_in_period(session, sub=sub, target=target, payer=payer, amount=amount, order_id=order_id)
        result = {"amount": amount, "expires_at": sub.expires_at, "warnings": warnings, "in_period": True}
        result["has_children"] = bool(await child_admins_of(session, uname))
    else:
        await _assert_target_allowed(session, current=current, target=target, sub=sub, profile=profile)
        result = await renew_subscription(
            session, sub=sub, plan=target, payer=payer, moving=True,
            fresh=FreshStart(amount=amount, worth=amount + offer.credit),
        )
    return await finish_package_change(
        session, owner=owner, profile_id=profile_id, target=target, changed=True, result=result
    )
