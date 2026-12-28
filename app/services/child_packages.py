"""The packages a representative offers its sub-representatives: making, changing and reading them.

A package only describes an offer. What it gives is checked again whenever it is given: the volume against the
representative's free room (``representative_share_changes``), groups and permissions against its own at that moment,
so a package made before the representative was narrowed never gives more than the representative has.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage, OrgPrincipal, PgAdminSubscription, PlanCategory, ResellerApplication, ResellerProfile
from app.services.catalog_pricing import MAX_PRICE
from app.services.db_safe import rollback_quiet
from app.services.org_principals import DEPTH_ONE
from app.services.pasarguard import get_pg, parse_group_ids
from app.services.plan_categories import AUDIENCE_CHILDREN, list_shop_categories, resolve_category_for_plan_write
from app.services.representative_child_period import MAX_DAYS
from app.services.representative_groups import GroupAccess, group_access
from app.services.representative_permissions import (
    ALWAYS_ON,
    NOT_OFFERED,
    PermissionAccess,
    first_permissions,
    offered_permission_groups,
    permissions_to_pass_on,
)
from app.services.representative_rights import staff_may_manage_children
from app.services.representative_share_changes import checked_share
from app.services.representative_shares import Share, ShareError
from app.services.resellers import OPEN_APPLICATION_STATUSES, join_perms, parse_perms
from app.services.shop_scope import ShopScopeError

NAME_MAX, TEXT_MAX, PACKAGES_MAX = 128, 255, 100

NOT_YOURS = "این پلن پیدا نشد"
NOT_ALLOWED = "ساخت پلن زیرمجموعه برای حساب شما باز نیست"
NAME_NEEDED = "نام پلن را بنویسید (حداکثر ۱۲۸ حرف)"
TEXT_TOO_LONG = "توضیح پلن حداکثر ۲۵۵ حرف است"
PRICE_INVALID = "قیمت باید عددی از صفر به بالا باشد"
DAYS_INVALID = "مدت پلن باید بین ۰ تا ۳۶۵۰ روز باشد"
TOO_MANY = "حداکثر ۱۰۰ پلن می‌توانید داشته باشید"
IN_USE = "زیرمجموعه‌ای این پلن را دارد؛ به جای حذف، خاموشش کنید"
HAS_REQUEST = "برای این پلن درخواست باز هست؛ اول تکلیف آن را روشن کنید یا پلن را خاموش کنید"
ORDER_INVALID = "ترتیب نمایش باید عددی از ۰ تا ۱۰۰۰۰۰ باشد"
MAX_ORDER = 100_000
IS_OFF = "این پلن خاموش است"
GROUPS_GONE = "گروه‌های این پلن دیگر در دسترس شما نیست؛ پلن را ویرایش کنید"
GROUP_NOT_OFFERED = "یکی از گروه‌های انتخاب‌شده در دسترس شما نیست؛ صفحه را تازه کنید"


@dataclass(frozen=True, slots=True)
class PackageValues:
    """What the form holds; groups or permissions of None stay as they are, in a new package all and the usual ones."""

    name: str
    gb: int
    users: int = 0
    duration_days: int = 0
    price: int = 0
    description: str = ""
    category_id: int | str | None = None
    group_ids: tuple[int, ...] | None = None
    permissions: tuple[str, ...] | None = None
    # Lower stands higher in the bot; None keeps the place.
    sort_order: int | None = None


@dataclass(frozen=True, slots=True)
class PackageTerms:
    """One package as it can be given right now."""

    package_id: int
    share: Share
    duration_days: int
    price: int
    # Empty: every group the representative has.
    group_ids: tuple[int, ...]
    permissions: str


@dataclass(frozen=True, slots=True)
class PackageChoices:
    """What the form offers: the representative's own groups and permissions."""

    groups: GroupAccess
    permissions: PermissionAccess


@dataclass(frozen=True, slots=True)
class PackageGroup:
    """Packages customers may choose from below one category; ``category`` is None for those without one."""

    category: PlanCategory | None
    packages: list[ChildPackage]


@dataclass(frozen=True, slots=True)
class PackageList:
    packages: list[ChildPackage]
    # How many sub-representatives have each package.
    holders: dict[int, int] = field(default_factory=dict)


BulkWork = Literal["toggle", "delete"]


@dataclass(frozen=True, slots=True)
class BulkResult:
    done: int
    refusals: tuple[str, ...]


def values_of(package: ChildPackage) -> PackageValues:
    """The package as the form holds it; groups and permissions stay as they are."""
    return PackageValues(
        name=package.name, gb=int(package.gb), users=int(package.users), duration_days=int(package.duration_days),
        price=int(package.price), description=package.description or "", category_id=package.category_id,
    )


async def own_profile(session: AsyncSession, staff: Mapping[str, Any] | None) -> ResellerProfile:
    """The signed-in level-1 representative's shop; everybody else is refused."""
    if not staff_may_manage_children(staff):
        raise PermissionError(NOT_ALLOWED)
    profile = await session.scalar(
        select(ResellerProfile).join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(OrgPrincipal.id == int((staff or {})["org_principal_id"]), OrgPrincipal.depth == DEPTH_ONE)
    )
    if profile is None or not profile.pg_admin_username:
        raise PermissionError(NOT_ALLOWED)
    return profile


async def packages_of(session: AsyncSession, shop_id: int, *, active_only: bool = False) -> list[ChildPackage]:
    query = select(ChildPackage).where(ChildPackage.owner_shop_id == int(shop_id))
    if active_only:
        query = query.where(ChildPackage.is_active.is_(True))
    return list(await session.scalars(query.order_by(ChildPackage.sort_order, ChildPackage.id).limit(PACKAGES_MAX)))


async def offered_groups(session: AsyncSession, shop_id: int) -> list[PackageGroup]:
    """What the shop offers, below its categories; packages without one come last.

    As in the customers' shop, a package waits with its category while that is off, and categories count only when
    one of them has a package.
    """
    categories = await list_shop_categories(session, reseller_id=int(shop_id), audience=AUDIENCE_CHILDREN)
    packages = await packages_of(session, shop_id, active_only=True)
    groups = [
        PackageGroup(category, own) for category in categories
        if (own := [package for package in packages if package.category_id == category.id])
    ]
    others = [package for package in packages if package.category_id is None] if groups else packages
    return [*groups, PackageGroup(None, others)] if others else groups


async def shown_packages(session: AsyncSession, shop_id: int) -> list[ChildPackage]:
    """The packages customers can find in the bot: on, and not hidden with their category."""
    return [package for group in await offered_groups(session, shop_id) for package in group.packages]


async def package_list(session: AsyncSession, staff: Mapping[str, Any] | None) -> PackageList:
    shop_id = int((await own_profile(session, staff)).user_id)
    rows = await session.execute(
        select(PgAdminSubscription.child_package_id, func.count()).join(
            ChildPackage, ChildPackage.id == PgAdminSubscription.child_package_id
        ).where(ChildPackage.owner_shop_id == shop_id).group_by(PgAdminSubscription.child_package_id)
    )
    return PackageList(await packages_of(session, shop_id), {int(key): int(count) for key, count in rows})


async def active_packages(session: AsyncSession, staff: Mapping[str, Any] | None) -> list[ChildPackage]:
    """What the signed-in representative can give a new sub-representative."""
    return await packages_of(session, int((await own_profile(session, staff)).user_id), active_only=True)


async def shop_package(session: AsyncSession, shop_id: int, package_id: object) -> ChildPackage:
    """A package of exactly this shop; ``ShareError`` otherwise."""
    found = None
    if isinstance(package_id, int) and not isinstance(package_id, bool):
        found = await session.scalar(
            select(ChildPackage).where(ChildPackage.id == package_id, ChildPackage.owner_shop_id == int(shop_id))
            .execution_options(populate_existing=True)
        )
    if found is None:
        raise ShareError(NOT_YOURS)
    return found


async def own_package(session: AsyncSession, staff: Mapping[str, Any] | None, package_id: int) -> ChildPackage:
    return await shop_package(session, int((await own_profile(session, staff)).user_id), package_id)


async def choices_for(
    session: AsyncSession, staff: Mapping[str, Any] | None, package: ChildPackage | None = None
) -> PackageChoices:
    """What can be ticked in the form; ``GroupError`` when the panel does not say which groups there are."""
    profile = await own_profile(session, staff)
    offered = permissions_to_pass_on(profile)
    chosen = parse_perms(first_permissions(profile) if package is None or package.permissions is None else package.permissions)
    permissions = PermissionAccess(offered_permission_groups(offered), frozenset(chosen) & offered)
    parent_admin = str(profile.pg_admin_username)
    await session.commit()  # Nothing stays open while the panel answers.
    groups = await group_access(get_pg(), parent_admin)
    if package is not None and package.pg_group_ids:
        groups = groups.with_chosen(parse_group_ids(package.pg_group_ids))
    return PackageChoices(groups, permissions)


def _whole(value: object, high: int, refusal: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
        raise ShareError(refusal)
    return value


def _group_text(chosen: Collection[int], offered: GroupAccess) -> str | None:
    ids = {choice.id for choice in offered.choices}
    if not set(chosen) <= ids:
        raise ShareError(GROUP_NOT_OFFERED)
    # «All of mine» stays that, so a group the representative gets later is not cut off.
    return None if not chosen or set(chosen) == ids else ",".join(str(group_id) for group_id in sorted(set(chosen)))


def _permission_text(chosen: Collection[str], profile: ResellerProfile) -> str:
    wanted = {str(key) for key in chosen} | {ALWAYS_ON}
    if not wanted <= permissions_to_pass_on(profile) | {ALWAYS_ON}:
        raise ShareError(NOT_OFFERED)
    return join_perms(wanted)


async def _own_category(
    session: AsyncSession, staff: dict[str, Any], wanted: int | str | None, package: ChildPackage | None
) -> int | None:
    try:
        return await resolve_category_for_plan_write(
            session, staff, wanted, expected_audience=AUDIENCE_CHILDREN,
            allow_inactive_id=package.category_id if package is not None else None,
        )
    except (ShopScopeError, ValueError) as exc:
        raise ShareError(str(exc)) from exc


async def save_package(
    session: AsyncSession, staff: dict[str, Any], values: PackageValues, *, package_id: int | None = None
) -> ChildPackage:
    """Make a package, or change one of the signed-in representative's own. Commits.

    Sub-representatives that have it keep what they got; the next renewal follows the new values.
    """
    profile = await own_profile(session, staff)
    package = await own_package(session, staff, package_id) if package_id is not None else None
    name, text = " ".join(values.name.split()), values.description.strip()
    if not 0 < len(name) <= NAME_MAX:
        raise ShareError(NAME_NEEDED)
    if len(text) > TEXT_MAX:
        raise ShareError(TEXT_TOO_LONG)
    share = checked_share(values.gb, values.users)
    fields = {
        "name": name, "description": text or None, "gb": share.gb, "users": share.users,
        "price": _whole(values.price, MAX_PRICE, PRICE_INVALID),
        "duration_days": _whole(values.duration_days, MAX_DAYS, DAYS_INVALID),
        "category_id": await _own_category(session, staff, values.category_id, package),
    }
    shop_id, parent_admin = int(profile.user_id), str(profile.pg_admin_username)
    if package is None and len(await packages_of(session, shop_id)) >= PACKAGES_MAX:
        raise ShareError(TOO_MANY)
    if values.sort_order is not None:
        fields["sort_order"] = _whole(values.sort_order, MAX_ORDER, ORDER_INVALID)
    if values.permissions is not None:
        fields["permissions"] = _permission_text(values.permissions, profile)
    if values.group_ids is not None:
        await session.commit()  # Nothing stays open while the panel answers.
        fields["pg_group_ids"] = _group_text(values.group_ids, await group_access(get_pg(), parent_admin))
    if package is None:
        package = ChildPackage(owner_shop_id=shop_id)
        session.add(package)
    for key, value in fields.items():
        setattr(package, key, value)
    await session.commit()
    return package


async def switch_package(session: AsyncSession, staff: Mapping[str, Any] | None, package_id: int, *, on: bool) -> ChildPackage:
    """An off package is not offered to anybody new; those who have it can still renew it."""
    package = await own_package(session, staff, package_id)
    package.is_active = on
    await session.commit()
    return package


async def delete_package(session: AsyncSession, staff: Mapping[str, Any] | None, package_id: int) -> str:
    """Remove a package nobody has; returns its name."""
    package = await own_package(session, staff, package_id)
    if await session.scalar(select(PgAdminSubscription.id).where(PgAdminSubscription.child_package_id == package.id).limit(1)):
        raise ShareError(IN_USE)
    if await session.scalar(
        select(ResellerApplication.id).where(
            ResellerApplication.child_package_id == package.id, ResellerApplication.status.in_(OPEN_APPLICATION_STATUSES)
        ).limit(1)
    ):
        raise ShareError(HAS_REQUEST)
    name = package.name
    await session.delete(package)
    await session.commit()
    return name


async def change_many(
    session: AsyncSession, staff: Mapping[str, Any] | None, package_ids: Collection[int], work: BulkWork
) -> BulkResult:
    """Turn packages on or off, or remove them, one by one; a refused one leaves the others changed."""
    await own_profile(session, staff)
    done, refusals = 0, []
    for package_id in package_ids:
        try:
            if work == "delete":
                await delete_package(session, staff, package_id)
            else:
                is_on = (await own_package(session, staff, package_id)).is_active
                await switch_package(session, staff, package_id, on=not is_on)
            done += 1
        except ShareError as exc:
            await rollback_quiet(session)
            refusals.append(str(exc))
    return BulkResult(done, tuple(refusals))


async def terms_of(session: AsyncSession, parent: ResellerProfile, package: ChildPackage, pg: Any) -> PackageTerms:
    """The package cut to what the representative has now; ``ShareError`` when none of its groups is left."""
    offered = permissions_to_pass_on(parent)
    keys = parse_perms(first_permissions(parent) if package.permissions is None else package.permissions)
    group_ids = tuple(parse_group_ids(package.pg_group_ids))
    terms = PackageTerms(
        package_id=int(package.id), share=Share(gb=int(package.gb), users=int(package.users)),
        duration_days=int(package.duration_days), price=int(package.price), group_ids=group_ids,
        permissions=join_perms({key for key in keys if key in offered} | {ALWAYS_ON}),
    )
    if not group_ids:
        return terms
    parent_admin = str(parent.pg_admin_username)
    await session.commit()  # Nothing stays open while the panel answers.
    has = {choice.id for choice in (await group_access(pg, parent_admin)).choices}
    left = tuple(group_id for group_id in group_ids if group_id in has)
    if not left:
        raise ShareError(GROUPS_GONE)
    return PackageTerms(terms.package_id, terms.share, terms.duration_days, terms.price, left, terms.permissions)


def start_period(sub: PgAdminSubscription, terms: PackageTerms, now: datetime) -> None:
    """Write a new period of this package: its time goes on from what is left. The caller commits."""
    sub.child_package_id = terms.package_id
    if terms.duration_days:
        left_until = sub.expires_at or now
        if left_until.tzinfo is None:
            left_until = left_until.replace(tzinfo=timezone.utc)
        sub.expires_at = max(now, left_until) + timedelta(days=terms.duration_days)
    else:
        sub.expires_at = None
    sub.last_renewed_at, sub.period_price = now, terms.price
    sub.renew_generation = int(sub.renew_generation or 0) + 1
