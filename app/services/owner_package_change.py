"""The platform owner moving a representative to another package, for free, from its wallet or by an invoice.

The prices and the engines are those of the representative's own change (``package_offers``,
``package_upgrade``, ``reseller_package``). Only the owner may choose a package with another role, other
permissions or groups, or a larger package that is not dearer; the representative then gets what the new
package gives. Whatever the family already uses, sold or passed on must still fit.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PackageChange, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import is_payg
from app.services.formatting import format_number
from app.services.hand_added import NONE_ADDED, HandAdded, hand_added_in, with_added
from app.services.numbers import to_fa_digits
from app.services.package_fit import FamilyNeed, family_blocker, read_family_need
from app.services.package_changes import open_change
from app.services.package_offers import (
    WAY_DIFFERENCE,
    WAY_FRESH,
    UpgradeOffer,
    may_start_fresh,
    owner_offers,
    unused_percent,
)
from app.services.package_upgrade import PRICE_CHANGED, current_offer, in_period_total, raise_in_period
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_roles import AdminRoleError, resolve_new_admin_role_id
from app.services.pg_admin_subscription import (
    FreshStart,
    compute_renew_invoice,
    get_or_create_subscription,
    get_subscription,
    renew_subscription,
)
from app.services.platform_identity import is_explicit_owner_staff
from app.services.representative_group_roles import plan_group_limit, plan_role_id
from app.services.representative_role import default_role_id
from app.services.representative_shares import child_admins_of
from app.services.reseller_package import (
    PACKAGE_LIST_LIMIT,
    RELATION_LABELS,
    RELATION_OTHER,
    RELATION_UPGRADE,
    STALE_PAGE,
    USAGE_UNREADABLE,
    AdminUsage,
    _assert_target_allowed,
    _family_blocker,
    _is_off_by_hand,
    _pg_username,
    _subscription_plans,
    drops_bought_extras,
    finish_package_change,
    owner_blocker,
    package_relation,
    plan_permissions,
    read_admin_usage,
    renew_package,
)
from app.services.reseller_shop_gates import assert_buys_from_the_platform, assert_shop_allows_renew
from app.services.resellers import join_perms
from app.services.switched_off import ADMIN_OFF

logger = logging.getLogger(__name__)

WAY_RENEW = "renew"
OWNER_WAYS = (WAY_DIFFERENCE, WAY_FRESH, WAY_RENEW)

OWNER_ONLY = "بستهٔ نماینده را فقط مالک عوض می‌کند"
WAY_CLOSED = "این تغییر دیگر ممکن نیست؛ صفحه را دوباره باز کنید"
NOT_FOUND = "بسته پیدا نشد"
PAYG_HAS_NO_PACKAGE = "نمایندهٔ مصرفی (PAYG) بستهٔ دوره‌ای ندارد"
CHILDREN_KEEP_ROLE = "این بسته نقش یا گروه‌های دیگری در پاسارگارد دارد ؛ برای نماینده‌ای که زیرنماینده دارد ممکن نیست"
ROLE_NOT_SET = "بسته عوض شد ولی نقش تازه در پاسارگارد ثبت نشد؛ از ویرایش نماینده «ذخیره» را بزنید"
RIGHTS_NOTE = "دسترسی‌ها و نقش نماینده هم مطابق این بسته می‌شود."
# Always open to a representative, like when it is made.
CORE_PERMISSIONS = ("dashboard", "shop_settings")


def assert_owner(staff: Mapping[str, object] | None) -> None:
    if not is_explicit_owner_staff(staff):
        raise ValueError(OWNER_ONLY)


@dataclass(frozen=True, slots=True)
class OwnerWay:
    way: str
    amount: int
    title: str
    explanation: str

    @property
    def may_be_invoiced(self) -> bool:
        """The credit of a fresh period changes by the day, so its price cannot wait for a payment."""
        return self.way != WAY_FRESH and self.amount > 0


@dataclass(frozen=True, slots=True)
class OwnerChoice:
    plan: ResellerPlan
    relation: str
    ways: tuple[OwnerWay, ...]
    blocked: str | None
    changes_rights: bool

    @property
    def label(self) -> str:
        return RELATION_LABELS[self.relation]


@dataclass(frozen=True, slots=True)
class OwnerChangeView:
    current: ResellerPlan | None
    generation: int
    expires_at: datetime | None
    choices: list[OwnerChoice]
    is_usage_known: bool
    # What the representative chose for its next period; a change from here replaces it.
    waiting: PackageChange | None = None

    def choice(self, plan_id: int) -> OwnerChoice | None:
        return next((one for one in self.choices if int(one.plan.id) == int(plan_id)), None)


@dataclass(frozen=True, slots=True)
class _NewRights:
    """What the new package changes beside the capacity; ``None`` keeps what the representative has."""

    permissions: tuple[str, ...] | None
    role_id: int | None


def _changes_permissions(current: ResellerPlan | None, target: ResellerPlan) -> bool:
    return current is None or plan_permissions(current) != plan_permissions(target)


def _changes_role(current: ResellerPlan | None, target: ResellerPlan) -> bool:
    return (
        current is None or current.pg_role_id != target.pg_role_id
        or set(plan_group_limit(current)) != set(plan_group_limit(target))
    )


def _relation(current: ResellerPlan | None, target: ResellerPlan) -> str:
    return RELATION_OTHER if current is None else package_relation(current, target)


def _in_period_blocker(
    target: ResellerPlan, sub: PgAdminSubscription, usage: AdminUsage, added: HandAdded, need: FamilyNeed
) -> str | None:
    # The usage counter goes on, so what is used counts beside what is sold.
    need = replace(need, sold_bytes=need.sold_bytes + usage.used_bytes)
    return family_blocker(with_added(in_period_total(sub, target), added), need)


def _way_of_offer(offer: UpgradeOffer) -> OwnerWay:
    title = "تا پایان همین دوره" if offer.way == WAY_DIFFERENCE else offer.title
    return OwnerWay(offer.way, offer.amount, title, offer.explanation)


def _renewal_way(target: ResellerPlan, sub: PgAdminSubscription | None) -> OwnerWay:
    invoice = compute_renew_invoice(target, sub, moving=True)
    days = int(target.duration_days or 0)
    if not days:
        text = "ظرفیت بسته همین حالا اعمال می‌شود. این بسته زمان ندارد."
    elif invoice.get("carry_remaining_period", True):
        text = f"مصرف بسته صفر می‌شود و {format_number(days)} روز به زمان مانده اضافه می‌شود."
    else:
        text = f"مصرف بسته صفر می‌شود و دوره از امروز {format_number(days)} روز است؛ زمان مانده منتقل نمی‌شود."
    return OwnerWay(WAY_RENEW, int(invoice["total"]), "تمدید با این بسته", to_fa_digits(text))


def may_have_package(profile: ResellerProfile | None) -> bool:
    return profile is not None and bool(profile.pg_admin_username) and not is_payg(profile)


async def _assert_has_a_package(session: AsyncSession, profile: ResellerProfile) -> None:
    await assert_buys_from_the_platform(session, profile)
    if is_payg(profile):
        raise ValueError(PAYG_HAS_NO_PACKAGE)


async def owner_change_view(session: AsyncSession, profile: ResellerProfile) -> OwnerChangeView:
    """Every other package, the ways to move to it now and what each costs."""
    await _assert_has_a_package(session, profile)
    uname = _pg_username(profile)
    sub = await get_subscription(session, uname)
    current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    usage, now = await read_admin_usage(uname), datetime.now(timezone.utc)
    added, need, unused = NONE_ADDED, FamilyNeed(), None
    if usage is not None:
        added = await hand_added_in(session, uname, usage.limits)
        need = await read_family_need(
            session, profile, own_users=usage.users, used_bytes=usage.used_bytes, count_now=False
        )
        if may_start_fresh(current, sub, now):
            unused = await unused_percent(session, sub, usage.used_bytes, added)
    has_children = bool(await child_admins_of(session, uname))
    choices = []
    for plan in (await _subscription_plans(session))[:PACKAGE_LIST_LIMIT]:
        if current is not None and int(plan.id) == int(current.id):
            continue
        blocked, ways = owner_blocker(current, plan), []
        if blocked is None and has_children and _changes_role(current, plan):
            blocked = CHILDREN_KEEP_ROLE
        if blocked is None:
            ways = [_way_of_offer(offer) for offer in owner_offers(current, plan, sub, now, unused_percent=unused)]
            ways.append(_renewal_way(plan, sub))
            if usage is not None and sub is not None:
                ways, blocked = _fitting(
                    ways, plan, sub, usage, added, need, is_upgrade=_relation(current, plan) == RELATION_UPGRADE,
                )
        choices.append(OwnerChoice(
            plan=plan, relation=_relation(current, plan), ways=tuple(ways), blocked=blocked,
            changes_rights=_changes_permissions(current, plan) or _changes_role(current, plan),
        ))
    return OwnerChangeView(
        current=current, generation=int(sub.renew_generation or 0) if sub else 0,
        expires_at=sub.expires_at if sub else None, choices=choices, is_usage_known=usage is not None,
        waiting=await open_change(session, sub),
    )


def _fitting(
    ways: list[OwnerWay], plan: ResellerPlan, sub: PgAdminSubscription, usage: AdminUsage, added: HandAdded, need: FamilyNeed,
    *, is_upgrade: bool,
) -> tuple[list[OwnerWay], str | None]:
    """The ways the family fits into, and the reason when there is none."""
    if _is_off_by_hand(sub, usage):
        return [], ADMIN_OFF
    in_period = renewed = None
    if not is_upgrade:
        in_period = _in_period_blocker(plan, sub, usage, added, need)
    if not is_upgrade or drops_bought_extras(sub, plan):
        renewed = _family_blocker(plan, sub, usage, added, need)
    kept = [one for one in ways if (in_period if one.way == WAY_DIFFERENCE else renewed) is None]
    return kept, None if kept else (renewed or in_period)


async def _new_rights(
    session: AsyncSession, profile: ResellerProfile, current: ResellerPlan | None, target: ResellerPlan
) -> _NewRights:
    """Worked out before any money moves, because the panel may refuse the role."""
    from app.services.pasarguard import get_pg

    permissions = role_id = None
    if _changes_permissions(current, target):
        wanted = plan_permissions(target)
        permissions = (*sorted(wanted), *(key for key in CORE_PERMISSIONS if key not in wanted))
    if _changes_role(current, target):
        if await child_admins_of(session, _pg_username(profile)):
            raise ValueError(CHILDREN_KEEP_ROLE)
        client = get_pg()
        chosen = int(target.pg_role_id) if target.pg_role_id else await default_role_id(client)
        try:
            role_id = await resolve_new_admin_role_id(client, await plan_role_id(client, target, chosen))
        except AdminRoleError as exc:
            raise ValueError(str(exc)) from exc
    return _NewRights(permissions=permissions, role_id=role_id)


async def _apply_rights(session: AsyncSession, profile_id: int, rights: _NewRights) -> str | None:
    """Give what the package gives; saved first, so saving the edit form repeats a role the panel did not take."""
    from app.services.pasarguard import get_pg

    if rights == _NewRights(None, None):
        return None
    profile = await session.get(ResellerProfile, profile_id)
    if rights.permissions is not None:
        profile.web_permissions = profile.bot_permissions = join_perms(list(rights.permissions))
        profile.can_approve_receipts = "payments" in rights.permissions
    if rights.role_id is not None:
        profile.pg_role_id = rights.role_id
    uname = str(profile.pg_admin_username)
    await session.commit()
    if rights.role_id is None:
        return None
    try:
        await get_pg().modify_admin(uname, {"role_id": rights.role_id})
    except (PasarGuardError, httpx.HTTPError, OSError):
        logger.warning("role of the new package not set admin=%s role=%s", uname, rights.role_id, exc_info=True)
        return ROLE_NOT_SET
    return None


async def _assert_fits_in_period(
    session: AsyncSession, profile: ResellerProfile, sub: PgAdminSubscription, target: ResellerPlan
) -> None:
    usage = await read_admin_usage(str(sub.pg_username))
    if usage is None:
        raise ValueError(USAGE_UNREADABLE)
    need = await read_family_need(
        session, profile, own_users=usage.users, used_bytes=usage.used_bytes, count_now=True
    )
    added = await hand_added_in(session, str(sub.pg_username), usage.limits)
    if blocked := _in_period_blocker(target, sub, usage, added, need):
        raise ValueError(blocked)


async def _price_now(
    session: AsyncSession, *, profile: ResellerProfile, current: ResellerPlan | None, target: ResellerPlan,
    sub: PgAdminSubscription, way: str,
) -> UpgradeOffer:
    if way == WAY_RENEW:
        return UpgradeOffer(WAY_RENEW, _renewal_way(target, sub).amount)
    return await current_offer(
        session, profile=profile, current=current, target=target, sub=sub, way=way, by_owner=True
    )


async def _target_of(session: AsyncSession, current: ResellerPlan | None, plan_id: int) -> ResellerPlan:
    target = await session.get(ResellerPlan, int(plan_id))
    if target is None:
        raise ValueError(NOT_FOUND)
    if blocked := owner_blocker(current, target):
        raise ValueError(blocked)
    if current is not None and int(target.id) == int(current.id):
        raise ValueError(WAY_CLOSED)
    return target


async def change_package(
    session: AsyncSession,
    *,
    user: BotUser,
    profile: ResellerProfile,
    plan_id: int,
    generation: int,
    way: str,
    charge_wallet: bool,
    agreed_amount: int | None = None,
    collected: int | None = None,
    order_id: int | None = None,
) -> dict:
    """Move ``user``'s shop to ``plan_id`` once per shown page.

    ``charge_wallet`` takes the price, at most ``agreed_amount``, from the representative's wallet; otherwise
    it is free, or paid already with ``collected`` of the invoice ``order_id``. The caller has checked that the owner asks.
    """
    await _assert_has_a_package(session, profile)
    await assert_shop_allows_renew(session, profile)
    if way not in OWNER_WAYS or (collected is not None and (charge_wallet or way == WAY_FRESH)):
        raise ValueError(WAY_CLOSED)
    uname, profile_id = _pg_username(profile), int(profile.id)
    current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    target = await _target_of(session, current, plan_id)
    sub = await get_or_create_subscription(session, uname)
    if int(sub.renew_generation or 0) != int(generation):
        raise ValueError(STALE_PAGE)
    if collected is None and _is_off_by_hand(sub, await read_admin_usage(uname)):
        raise ValueError(ADMIN_OFF)
    offer = None
    if collected is None:
        offer = await _price_now(session, profile=profile, current=current, target=target, sub=sub, way=way)
        if charge_wallet and agreed_amount is not None and offer.amount > int(agreed_amount):
            raise ValueError(PRICE_CHANGED)
    rights = await _new_rights(session, profile, current, target)
    is_order = collected is not None
    if way == WAY_RENEW:
        result = await renew_package(
            session, owner=user, profile=profile, plan_id=plan_id, generation=generation, charge_wallet=charge_wallet,
            collected=int(collected or 0), by_owner=True, notify_owner=is_order, order_id=order_id,
        )
    else:
        result = await _change_now(
            session, profile=profile, current=current, target=target, sub=sub, offer=offer,
            payer=user if charge_wallet else None, collected=collected, order_id=order_id,
        )
        result = await finish_package_change(
            session, owner=user, profile_id=profile_id, target=target, changed=True, result=result, notify_owner=is_order,
        )
    if warning := await _apply_rights(session, profile_id, rights):
        result["warnings"] = [*result["warnings"], warning]
    return result


async def _change_now(
    session: AsyncSession, *, profile: ResellerProfile, current: ResellerPlan | None, target: ResellerPlan,
    sub: PgAdminSubscription, offer: UpgradeOffer | None, payer: BotUser | None, collected: int | None,
    order_id: int | None,
) -> dict:
    """The two ways that do not wait for the period to end; ``offer`` is None for a paid invoice."""
    if offer is not None and offer.way == WAY_FRESH:
        await _assert_target_allowed(session, current=current, target=target, sub=sub, profile=profile, by_owner=True)
        # Free of charge, only the rest of the old payment counts as paid for the new period.
        fresh = FreshStart(amount=offer.amount, worth=offer.credit + (offer.amount if payer is not None else 0))
        return await renew_subscription(
            session, sub=sub, plan=target, payer=payer, charge_wallet=payer is not None, moving=True, fresh=fresh,
        )
    if _relation(current, target) != RELATION_UPGRADE:
        await _assert_fits_in_period(session, profile, sub, target)
    amount = int(collected or 0) if offer is None else (offer.amount if payer is not None else 0)
    warnings = await raise_in_period(session, sub=sub, target=target, payer=payer, amount=amount, order_id=order_id)
    return {
        "amount": amount, "expires_at": sub.expires_at, "warnings": warnings, "in_period": True,
        "has_children": bool(await child_admins_of(session, str(sub.pg_username))),
    }
