"""What a representative sees and does with its sub-representatives, for the web panel and the bot alike.

Every function takes the signed-in staff and checks scope again on the record it touches: the owner
reaches every sub-representative, a level-1 representative only its own.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    ChildPackage,
    OrgPrincipal,
    OrgPrincipalProvision,
    PgAdminSubscription,
    ResellerProfile,
    UserService,
)
from app.services.billing import GB, is_payg, payg_spendable_for_charges
from app.services.child_change_notices import (
    tell_end,
    tell_groups,
    tell_new_login,
    tell_permissions,
    tell_renewed,
    tell_share,
    tell_switched,
)
from app.services.child_packages import IS_OFF, packages_of, shop_package
from app.services.delete_reason import delete_reason_too_short
from app.services.list_query import build_list_pager, fold_search_text, ilike_pattern, list_offset
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO, STATUS_ACTIVE
from app.services.owner_telegram_link import IssuedLink, issue_owner_link, needs_owner_link
from app.services.pasarguard import get_pg
from app.services.platform_identity import is_explicit_owner_staff
from app.services.prepaid_shares import PrepaidOffer, Purchase, paid_gb_of, price_for_children
from app.services.principal_l2_lifecycle import (
    PrincipalLifecycleError,
    assert_level2_managed_by,
    disable_level2_principal,
    enable_level2_principal,
    load_management_actor,
)
from app.services.representative_access import close_login, renew_password
from app.services.representative_child_period import set_child_end
from app.services.representative_child_renewal import Renewed, renew_child
from app.services.representative_creation import STATUS_PENDING
from app.services.representative_groups import GroupAccess, GroupsChanged, group_access, set_child_groups
from app.services.representative_parent_state import ChildState, child_state, children_query
from app.services.representative_permissions import PermissionAccess, permission_access, set_child_permissions
from app.services.representative_rights import CreationState, creation_state
from app.services.representative_share_changes import (
    Family,
    Room,
    ShareResult,
    load_family,
    parent_room,
    portion_of,
    read_admin_use,
    set_child_share,
    take_back_unsold,
)
from app.services.representative_shares import Share, ShareError, shares_passed_on, total_of
from app.services.resellers import notify_reseller_revoked, revoke_reseller
from app.services.shop_closing import handed_over_note
from app.services.user_search import bot_user_search_clause, clean_handle, folded_column
from app.services.users_ops import days_until
from app.services.volume_allocation import committed_by_shop

TURN_OFF_EFFECT = "فروش و ورود این زیرمجموعه بسته می‌شود. سرویس مشتریانش وصل می‌ماند و حجمش آزاد نمی‌شود."
TURN_OFF_EFFECT_EARLIER = "ورود این زیرمجموعه بسته می‌شود. سرویس مشتریانش وصل می‌ماند."

EARLIER_PAYG = (
    "این زیرمجموعه از قبل با پرداخت به‌اندازهٔ مصرف کار می‌کند. با ذخیرهٔ حجم، برای همیشه به حجم ثابت می‌رود."
)
EARLIER_PREPAID = (
    "این زیرمجموعه از قبل ساخته شده و مثل گذشته کار می‌کند. با ذخیرهٔ حجم بیشتر، فقط پول حجم اضافه گرفته می‌شود."
)
EARLIER_OUTSIDE = (
    "این زیرمجموعه از قبل ساخته شده و مثل گذشته کار می‌کند؛ حجمش از پلن بالادست کم نمی‌شود. "
    "با ذخیرهٔ حجم، از این پس سهمی از پلن بالادست می‌شود."
)

REMOVE_EFFECT = (
    "پنل، ربات و ورود این زیرمجموعه حذف می‌شود و برگشت ندارد. مشتریان، سرویس‌ها و کیف پولشان بدون تغییر به "
    "نمایندهٔ بالادست می‌رسند و حجم مصرف‌نشده آزاد می‌شود."
)
RENEW_EFFECT = (
    "زمان پلن به زمان مانده اضافه می‌شود. اگر از دورهٔ قبلش خودتان تمدید نکرده باشید، حجم پلن هم از حجم آزاد شما کم می‌شود."
)
REASON_NEEDED = "علت حذف را بنویسید (حداقل ۳ کاراکتر)؛ برای خود زیرمجموعه فرستاده می‌شود"

LOGIN_CLOSED_LATER = "غیرفعال شد. پاسارگارد پاسخ نداد؛ بستن ورود او به پاسارگارد خودکار تکرار می‌شود"


@dataclass(frozen=True, slots=True)
class ChildCard:
    """One sub-representative as the list and its card show it."""

    principal_id: int
    shop_id: int
    username: str
    name: str
    share: Share
    sold_gb: int
    is_on: bool
    is_cut: bool
    is_pending: bool
    is_payg: bool
    has_telegram: bool
    refusal: str | None
    # False for one made before shares existed: it works as it did, outside its parent's package.
    in_family: bool = True
    # The parent pays per use, so it bought this volume: paid volume is not taken back.
    is_prepaid: bool = False
    # Its own end, given by its parent; None: it works for as long as its parent's package does.
    ends_at: datetime | None = None
    has_ended: bool = False
    # The part of the share that goes back when its parent's own renewal empties the counters.
    period_gb: int = 0
    package_id: int | None = None
    package_name: str = ""
    # Counts its renewals; a renewal form sends back the one it showed.
    generation: int = 0

    @property
    def fixed_gb(self) -> int:
        return self.share.gb - self.period_gb

    @property
    def unsold_gb(self) -> int:
        """Volume the parent could take back; none while it is not a share of the parent's package."""
        return max(0, self.share.gb - self.sold_gb) if self.in_family and not self.is_prepaid else 0

    @property
    def earlier_note(self) -> str:
        """What giving a volume changes for one that does not share its parent's package yet."""
        if self.is_payg:
            return EARLIER_PAYG
        if self.in_family:
            return ""
        return EARLIER_PREPAID if self.is_prepaid else EARLIER_OUTSIDE

    @property
    def days_left(self) -> int | None:
        """Whole days until its own end; None without one."""
        return days_until(self.ends_at)

    @property
    def turn_off_effect(self) -> str:
        """What turning it off does, for the question before it."""
        return TURN_OFF_EFFECT if self.in_family else TURN_OFF_EFFECT_EARLIER

    @property
    def status(self) -> tuple[str, str]:
        """Badge class and Persian word, the most important state first."""
        checks = (
            (self.is_pending, "pending", "در حال ساخت"),
            (not self.is_on, "neutral", "غیرفعال"),
            (self.has_ended, "rejected", "زمان تمام شده"),
            (self.is_cut, "rejected", "متوقف"),
            (self.in_family and not self.share.gb and not self.is_payg, "rejected", "بدون حجم"),
            (self.refusal is not None, "warn", "فروش بسته"),
        )
        return next(((badge, word) for hit, badge, word in checks if hit), ("ok", "فعال"))


@dataclass(frozen=True, slots=True)
class OwnPackage:
    """The representative's own package next to what it passed on; a zero total is unlimited."""

    total: Share
    passed_on: Share


async def _sold_bytes(session: AsyncSession, shop_ids: list[int]) -> dict[int, int]:
    """What these shops have given their customers; only shops held to a limit are counted on the panel."""
    rows = await session.execute(
        select(UserService.shop_id, func.coalesce(func.sum(UserService.quota_data_limit_bytes), 0))
        .where(
            UserService.shop_id.in_(shop_ids), UserService.is_cancelled.is_(False), UserService.quota_data_limit_bytes > 0
        )
        .group_by(UserService.shop_id)
    )
    return {int(shop_id): int(total) for shop_id, total in rows} | await committed_by_shop(session, shop_ids)


def _card(row: Any, state: ChildState, user: BotUser, sold: int, *, pending: bool, package: str, now: datetime) -> ChildCard:
    child, principal, sub, parent = row[0], row[1], row[2], row[4]
    return ChildCard(
        principal_id=int(principal.id), shop_id=int(child.user_id), username=str(child.pg_admin_username or ""),
        name=str(user.full_name or user.username or child.pg_admin_username or ""), share=total_of(sub),
        sold_gb=-(-sold // int(GB)), is_on=state.child_on, is_cut=not child.is_active or state.cut_now(now),
        is_pending=pending, is_payg=is_payg(child), has_telegram=not needs_owner_link(user),
        refusal=state.sale_refusal(), in_family=state.in_family, is_prepaid=parent is not None and is_payg(parent),
        ends_at=state.own_end, has_ended=state.in_family and state.own_ended,
        period_gb=portion_of(sub).period_gb if state.in_family else 0,
        package_id=sub.child_package_id if sub is not None else None, package_name=package,
        generation=int(sub.renew_generation or 0) if sub is not None else 0,
    )


async def _package_names(session: AsyncSession, package_ids: set[int | None]) -> dict[int | None, str]:
    wanted = [package_id for package_id in package_ids if package_id is not None]
    if not wanted:
        return {}
    rows = await session.execute(select(ChildPackage.id, ChildPackage.name).where(ChildPackage.id.in_(wanted)))
    return {package_id: name for package_id, name in rows}


async def _cards(session: AsyncSession, rows: list[Any]) -> list[ChildCard]:
    now = datetime.now(timezone.utc)
    shop_ids = [int(row[0].user_id) for row in rows]
    if not shop_ids:
        return []
    sold = await _sold_bytes(session, shop_ids)
    users = {int(u.id): u for u in await session.scalars(select(BotUser).where(BotUser.id.in_(shop_ids)))}
    pending = set(await session.scalars(select(OrgPrincipalProvision.principal_id).where(
        OrgPrincipalProvision.principal_id.in_([int(row[1].id) for row in rows]),
        OrgPrincipalProvision.status == STATUS_PENDING,
    )))
    packages = await _package_names(session, {row[2].child_package_id for row in rows if row[2] is not None})
    return [
        _card(row, child_state(row, now), users[int(row[0].user_id)], sold.get(int(row[0].user_id), 0),
              pending=int(row[1].id) in pending,
              package=packages.get(row[2].child_package_id, "") if row[2] is not None else "", now=now)
        for row in rows
    ]


@dataclass(frozen=True, slots=True)
class ChildLink:
    """What the owner's list needs about a shop that is a sub-representative."""

    principal_id: int
    is_on: bool


async def sub_representative_links(session: AsyncSession, shop_ids: list[int]) -> dict[int, ChildLink]:
    """Every shop in ``shop_ids`` that is a sub-representative, for the owner's list."""
    rows = await session.execute(
        select(ResellerProfile.user_id, OrgPrincipal.id, OrgPrincipal.status)
        .join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(OrgPrincipal.depth == DEPTH_TWO, ResellerProfile.user_id.in_(shop_ids))
    )
    return {int(shop): ChildLink(int(principal_id), str(status) == STATUS_ACTIVE) for shop, principal_id, status in rows}


CHILDREN_PAGE_SIZE = 50
CHILD_SORT_NEWEST = "n"
CHILD_SORT_NAME = "a"
CHILD_SORT_VOLUME = "g"


@dataclass(frozen=True, slots=True)
class ChildrenPage:
    cards: list[ChildCard]
    pager: dict[str, Any]
    sort: str


def _child_order(child: Any, sort: str) -> list[Any]:
    if sort == CHILD_SORT_NAME:
        return [func.lower(child.pg_admin_username).asc()]
    if sort == CHILD_SORT_VOLUME:
        volume = (
            select(func.coalesce(PgAdminSubscription.base_gb, 0) + PgAdminSubscription.added_gb)
            .where(PgAdminSubscription.pg_username == child.pg_admin_username).correlate(child).scalar_subquery()
        )
        return [func.coalesce(volume, 0).desc()]
    return []


async def children_page(
    session: AsyncSession, staff: Mapping[str, Any] | None, *, search: str = "", sort: str = "", page: int = 1,
    size: int = CHILDREN_PAGE_SIZE,
) -> ChildrenPage:
    """One page of the signed-in representative's own sub-representatives, searched and ordered over all of them."""
    actor = await load_management_actor(session, staff)
    query, child = children_query()
    parents = select(OrgPrincipal.id).where(OrgPrincipal.id == int(actor.id), OrgPrincipal.depth == DEPTH_ONE)
    query = query.where(child.id.in_(_profiles_below(parents)))
    person = bot_user_search_clause(search)
    if person is not None:
        pattern = ilike_pattern(fold_search_text(clean_handle(search)))
        query = query.join(BotUser, BotUser.id == child.user_id).where(
            or_(person, folded_column(child.pg_admin_username).like(pattern, escape="\\"))
        )
    ids = query.with_only_columns(child.id).distinct().order_by(None).subquery()
    total = int(await session.scalar(select(func.count()).select_from(ids)) or 0)
    pager = build_list_pager(page=page, page_size=size, fetched=size, total=total)
    sort = sort if sort in (CHILD_SORT_NAME, CHILD_SORT_VOLUME) else CHILD_SORT_NEWEST
    rows = await session.execute(
        query.order_by(*_child_order(child, sort), child.id.desc()).offset(list_offset(pager["page"], size)).limit(size)
    )
    return ChildrenPage(cards=await _cards(session, list(rows.all())), pager=pager, sort=sort)


def _profiles_below(parents: Any) -> Any:
    return select(OrgPrincipal.reseller_profile_id).where(OrgPrincipal.parent_id.in_(parents))


async def managed_family(session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int) -> Family:
    """The family of a sub-representative this staff manages; ``PrincipalLifecycleError`` or ``ShareError`` else."""
    actor = await load_management_actor(session, staff)
    await assert_level2_managed_by(session, actor, int(principal_id))
    return await load_family(session, int(principal_id))


async def child_card(session: AsyncSession, family: Family) -> ChildCard:
    query, child = children_query()
    rows = (await session.execute(query.where(child.user_id == family.child_shop_id).limit(1))).all()
    cards = await _cards(session, list(rows))
    if not cards:
        raise PrincipalLifecycleError("زیرمجموعه یافت نشد", code="not_found")
    return cards[0]


@dataclass(frozen=True, slots=True)
class OwnShare:
    """A sub-representative's own share and when it ends: its own end or the package's, whichever is first."""

    card: ChildCard
    expires_at: datetime | None


async def own_share(session: AsyncSession, staff: Mapping[str, Any]) -> OwnShare | None:
    """The signed-in sub-representative's share; None for everyone else, and for one without a share."""
    if staff.get("org_depth") != DEPTH_TWO or not staff.get("org_principal_id"):
        return None
    return await _own_share(
        session, select(OrgPrincipal.reseller_profile_id).where(OrgPrincipal.id == int(staff["org_principal_id"]))
    )


async def shop_share(session: AsyncSession, shop_id: int) -> OwnShare | None:
    """The share of the sub-representative that owns this shop; None as in ``own_share``."""
    return await _own_share(session, select(ResellerProfile.id).where(ResellerProfile.user_id == int(shop_id)))


async def _own_share(session: AsyncSession, mine: Any) -> OwnShare | None:
    query, child = children_query()
    row = (await session.execute(query.where(child.id == mine.scalar_subquery()).limit(1))).first()
    if row is None or not row[0].shares_parent_package:
        return None
    parent, parent_sub = row[4], row[5]
    card = (await _cards(session, [row]))[0]
    bound = parent_sub is not None and not (parent is not None and is_payg(parent))
    ends = [moment for moment in (card.ends_at, parent_sub.expires_at if bound else None) if moment is not None]
    return OwnShare(card=card, expires_at=min(ends, default=None))


async def own_package_of(session: AsyncSession, staff: Mapping[str, Any]) -> OwnPackage | None:
    """The signed-in representative's package and what it passed on; None without a PasarGuard admin."""
    profile = await _staff_profile(session, staff)
    return await own_package(session, str(profile.pg_admin_username)) if profile and profile.pg_admin_username else None


async def own_creation_state(session: AsyncSession, staff: Mapping[str, Any]) -> CreationState:
    """Whether the signed-in representative may make another sub-representative, and how many its package allows."""
    return await creation_state(session, int(staff.get("org_principal_id") or 0))


async def own_room(session: AsyncSession, staff: Mapping[str, Any]) -> Room:
    """What the signed-in representative can give a new sub-representative; raises as ``room_for``."""
    profile = await _staff_profile(session, staff)
    return await room_for(session, int(profile.user_id) if profile else 0)


async def _staff_profile(session: AsyncSession, staff: Mapping[str, Any]) -> ResellerProfile | None:
    return await session.scalar(
        select(ResellerProfile)
        .join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(OrgPrincipal.id == int(staff.get("org_principal_id") or 0))
    )


async def own_package(session: AsyncSession, parent_admin: str) -> OwnPackage:
    sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == parent_admin))
    return OwnPackage(total=total_of(sub), passed_on=await shares_passed_on(session, parent_admin))


async def room_for(
    session: AsyncSession, parent_shop_id: int, *, except_child: str | None = None
) -> Room:
    """What the parent can pass on right now, with its live use; ``ShareError`` when the panel is silent."""
    parent = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(parent_shop_id)))
    if parent is None or not parent.pg_admin_username:
        raise PrincipalLifecycleError("زیرمجموعه یافت نشد", code="not_found")
    await session.commit()  # Nothing stays open while the panel answers.
    use = await read_admin_use(session, get_pg(), str(parent.pg_admin_username))
    return await parent_room(session, parent, use, except_child=except_child)


async def change_share(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, *, gb: object, users: object,
    expected_amount: int | None = None, period_gb: object = None,
) -> ShareResult:
    """Save the share; ``expected_amount`` is the price a PAYG parent's form showed for the added volume."""
    family = await managed_family(session, staff, principal_id)
    purchase = Purchase(expected_amount, by_owner=is_explicit_owner_staff(dict(staff or {})))
    before = await _share_of(session, family)
    result = await set_child_share(session, family, gb=gb, users=users, pg=get_pg(), purchase=purchase, period_gb=period_gb)
    return await _shared(session, family, before, result)


async def _share_of(session: AsyncSession, family: Family) -> Share:
    return total_of(await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == family.child_admin)
    ))


async def _shared(session: AsyncSession, family: Family, before: Share, result: ShareResult) -> ShareResult:
    if result.share != before:
        await tell_share(session, family.child_shop_id, result.share)
    return result


async def packages_for(session: AsyncSession, family: Family, current_id: int | None = None) -> list[ChildPackage]:
    """The packages this sub-representative can be renewed with: its own first, then every other one that is on."""
    packages = [p for p in await packages_of(session, family.parent_shop_id) if p.is_active or p.id == current_id]
    return sorted(packages, key=lambda package: package.id != current_id)


async def package_of_parent(session: AsyncSession, family: Family, package_id: int) -> ChildPackage:
    return await shop_package(session, family.parent_shop_id, package_id)


def renewal_price(offer: PrepaidOffer, card: ChildCard, package: ChildPackage) -> int:
    """What a PAYG parent pays for the next period: the package's volume, and what the share has not paid yet."""
    return offer.amount_for(card.share.gb + int(package.gb))


async def renew(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, *, package_id: object, generation: int,
    expected_amount: int | None = None,
) -> Renewed:
    """Start the next period with one of the parent's packages; the same form sent twice renews once."""
    family = await managed_family(session, staff, principal_id)
    card = await child_card(session, family)
    package = await package_of_parent(session, family, package_id)
    if not package.is_active and package.id != card.package_id:
        raise ShareError(IS_OFF)
    purchase, name = Purchase(expected_amount, by_owner=is_explicit_owner_staff(dict(staff or {}))), package.name
    done = await renew_child(session, family, package, generation=generation, pg=get_pg(), purchase=purchase)
    await tell_renewed(session, family.child_shop_id, package=name, share=done.share, ends_at=done.ends_at)
    return done


async def change_end(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, days: object
) -> datetime | None:
    """Give a sub-representative ``days`` from now, or no end of its own (None)."""
    family = await managed_family(session, staff, principal_id)
    before = await session.scalar(
        select(PgAdminSubscription.expires_at).where(PgAdminSubscription.pg_username == family.child_admin)
    )
    ends_at = await set_child_end(session, family, days)
    if ends_at != before:
        await tell_end(session, family.child_shop_id, ends_at)
    return ends_at


async def _offer(session: AsyncSession, parent: ResellerProfile | None, *, paid_gb: int = 0) -> PrepaidOffer | None:
    if parent is None or not is_payg(parent):
        return None
    return PrepaidOffer(
        price_per_gb=await price_for_children(session, parent),
        spendable=await payg_spendable_for_charges(session, parent), paid_gb=paid_gb,
    )


async def offer_for_new(session: AsyncSession, staff: Mapping[str, Any]) -> PrepaidOffer | None:
    """What volume for a new sub-representative costs the signed-in representative; None for a fixed package."""
    return await _offer(session, await _staff_profile(session, staff))


async def offer_for(session: AsyncSession, staff: Mapping[str, Any] | None, family: Family) -> PrepaidOffer | None:
    """What more volume for this sub-representative costs its parent; None when nothing is charged.

    ``ShareError`` when the panel does not say how much one from before shares existed has used.
    """
    parent = await _shop(session, family.parent_shop_id)
    child = await _shop(session, family.child_shop_id)
    if parent is None or child is None or not is_payg(parent):
        return None
    if not await price_for_children(session, parent) and is_explicit_owner_staff(dict(staff or {})):
        return None
    current = await _share_of(session, family)
    used_gb = sold_bytes = 0
    if is_payg(child) or not current.gb:
        await session.commit()  # Nothing stays open while the panel answers.
        use = await read_admin_use(session, get_pg(), family.child_admin, with_customers=is_payg(child))
        used_gb, sold_bytes = use.used_gb, use.sold_bytes
    paid_gb = await paid_gb_of(session, child, current, used_gb=used_gb, sold_bytes=sold_bytes)
    return await _offer(session, parent, paid_gb=paid_gb)


async def _shop(session: AsyncSession, shop_id: int) -> ResellerProfile | None:
    return await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))


async def groups_for_new(session: AsyncSession, staff: Mapping[str, Any]) -> GroupAccess:
    """The groups the signed-in representative can give a new sub-representative; ``GroupError`` when unreadable."""
    profile = await _staff_profile(session, staff)
    parent_admin = str(profile.pg_admin_username or "") if profile else ""
    await session.commit()  # Nothing stays open while the panel answers.
    return await group_access(get_pg(), parent_admin) if parent_admin else GroupAccess(())


async def groups_of(session: AsyncSession, family: Family) -> GroupAccess:
    """The groups of a sub-representative among its parent's; ``GroupError`` when unreadable."""
    await session.commit()  # Nothing stays open while the panel answers.
    return await group_access(get_pg(), family.parent_admin, family.child_admin)


async def change_groups(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, group_ids: Collection[int]
) -> GroupsChanged:
    family = await managed_family(session, staff, principal_id)
    done = await set_child_groups(session, family, group_ids, client=get_pg())
    if done.is_new:
        await tell_groups(session, family.child_shop_id, done)
    return done


async def permissions_of(session: AsyncSession, family: Family) -> PermissionAccess:
    return await permission_access(session, family)


async def change_permissions(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, keys: Collection[str]
) -> PermissionAccess:
    family = await managed_family(session, staff, principal_id)
    before = await permission_access(session, family)
    saved = await set_child_permissions(session, family, keys)
    if saved.chosen != before.chosen:
        await tell_permissions(session, family.child_shop_id)
    return saved


async def take_back(session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int) -> ShareResult:
    family = await managed_family(session, staff, principal_id)
    purchase = Purchase(by_owner=is_explicit_owner_staff(dict(staff or {})))
    before = await _share_of(session, family)
    return await _shared(session, family, before, await take_back_unsold(session, family, pg=get_pg(), purchase=purchase))


async def new_login(session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int) -> tuple[str, str]:
    family = await managed_family(session, staff, principal_id)
    login = await renew_password(session, principal_id)
    await tell_new_login(session, family.child_shop_id)
    return login


async def telegram_link(session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int) -> IssuedLink:
    family = await managed_family(session, staff, principal_id)
    return await issue_owner_link(session, shop_id=family.child_shop_id)


async def switch_child(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, *, on: bool
) -> str | None:
    """Turn a sub-representative on or off; returns what is still to come, if anything. Commits."""
    child = await session.get(OrgPrincipal, int(principal_id))
    was_on = child is not None and str(child.status) == STATUS_ACTIVE
    # Both check that this staff manages the account. One without a shop of its own can be turned off too.
    await (enable_level2_principal if on else disable_level2_principal)(session, staff, principal_id)
    shop_id = await session.scalar(select(ResellerProfile.user_id).where(ResellerProfile.id == child.reseller_profile_id))
    await session.commit()
    closed = on or await close_login(session, principal_id)
    if on != was_on and shop_id is not None:
        await tell_switched(session, int(shop_id), on=on)
    return None if closed else LOGIN_CLOSED_LATER


async def remove_child(
    session: AsyncSession, staff: Mapping[str, Any] | None, principal_id: int, *, reason: str, actor: str
) -> str:
    """Delete a sub-representative for good; its customers, their money and its volume go to its parent.

    Returns what arrived there, in one sentence. ``ValueError`` when something still waits or the panel refused:
    the sub-representative stays as it was, and a second try goes on from there.
    """
    family = await managed_family(session, staff, principal_id)
    if delete_reason_too_short(reason):
        raise ValueError(REASON_NEEDED)
    info = await revoke_reseller(session, family.child_shop_id, delete_pg_admin=True, reason=reason)
    person = await session.get(BotUser, family.child_shop_id)
    await notify_reseller_revoked(int(info["telegram_id"]), reason, session=session, user=person, actor=actor)
    return handed_over_note(info, to_reader=not is_explicit_owner_staff(dict(staff or {})))
