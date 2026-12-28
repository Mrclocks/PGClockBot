"""A customer asks a representative, in its bot, to become its sub-representative, or renews that.

The same checks run when the request is made, again right before it is paid and a last time when it is carried out:
is the representative still working, has it a free place, the volume and users, and the money for them. An open
request holds what it asks for (``child_application_holds``), so two customers never pay for the same volume.
A customer is never told the representative's own numbers, only that the package cannot be given now.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TypeVar

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    ChildPackage,
    Order,
    OrgPrincipal,
    PgAdminSubscription,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerProfile,
    Role,
)
from app.services.billing import is_payg
from app.services.child_application_holds import HOLD_TIME, KIND_NEW, NOT_OPEN, held_for_applications
from app.services.child_application_notices import tell_shop_waiting
from app.services.child_packages import IS_OFF, shop_package, shown_packages, terms_of
from app.services.child_offers import place_refusal
from app.services.child_sales import open_shop, selling_shop
from app.services.db_safe import rollback_quiet
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO, STATUS_ACTIVE
from app.services.package_children import ANY_NUMBER
from app.services.pasarguard import get_pg
from app.services.prepaid_shares import share_cost
from app.services.representative_child_renewal import new_portion
from app.services.representative_groups import GroupError
from app.services.representative_rights import creation_state
from app.services.representative_share_changes import (
    Family,
    assert_fits_room,
    load_family,
    look_ahead,
    parent_room,
    read_admin_use,
)
from app.services.representative_shares import Share, ShareError
from app.services.reseller_access import is_representative
from app.services.resellers import (
    OPEN_APPLICATION_STATUSES,
    RENEWAL_APPLICATION,
    assert_no_open_application,
    check_requested_username,
    lock_applicant,
    save_application,
)
from app.services.volume_allocation import lock_reseller_profile

logger = logging.getLogger(__name__)
# A TypeVar, not ``def f[T]``: the installer also runs the panel on Python 3.11.
T = TypeVar("T")
MENU_BUY, MENU_OWN = "buy", "own"

SALES_CLOSED = "فعلاً پنل فروش ارائه نمی‌شود"
NO_ROOM_NOW = "الان جایی برای پنل فروش تازه نیست؛ کمی بعد دوباره سر بزنید"
UNAVAILABLE = "این پلن الان قابل ارائه نیست؛ پلن دیگری انتخاب کنید یا کمی بعد دوباره سر بزنید"
RENEWAL_UNAVAILABLE = "تمدید الان ممکن نیست؛ کمی بعد دوباره تلاش کنید یا به پشتیبانی پیام بدهید"
HAS_SHOP = "شما هم‌اکنون نماینده هستید"
ADMIN_NEEDS_NONE = "ادمین نیاز به درخواست ندارد"
NOT_RENEWABLE = "برای شما پلنی ثبت نشده است؛ برای تمدید به پشتیبانی پیام بدهید"
NO_PLACE = "جای خالی برای زیرمجموعهٔ تازه نمانده است؛ درخواست‌های باز هم جا نگه می‌دارند"


@dataclass(frozen=True, slots=True)
class Membership:
    """A customer of this bot who already is the representative's sub-representative."""

    principal_id: int
    package: ChildPackage | None
    ends_at: datetime | None
    is_on: bool

    @property
    def has_ended(self) -> bool:
        return self.ends_at is not None and self.ends_at <= datetime.now(timezone.utc)


async def refusal_for(session: AsyncSession, buyer: BotUser, shop_id: int) -> str | None:
    """Why this person cannot become a sub-representative at all."""
    if buyer.role == Role.ADMIN.value:
        return ADMIN_NEEDS_NONE
    if int(buyer.id) == int(shop_id) or await is_representative(session, buyer):
        return HAS_SHOP
    return None


def is_onlooker(buyer: BotUser, shop_id: int) -> bool:
    """The platform's admin or the shop's owner: sees what customers see, and is refused only when buying."""
    return buyer.role == Role.ADMIN.value or int(buyer.id) == int(shop_id)


async def membership_of(session: AsyncSession, buyer_id: int, shop_id: int) -> Membership | None:
    """The buyer's own sub-representation below exactly this shop."""
    parent = select(OrgPrincipal.id).join(ResellerProfile, ResellerProfile.id == OrgPrincipal.reseller_profile_id).where(
        ResellerProfile.user_id == int(shop_id), OrgPrincipal.depth == DEPTH_ONE
    )
    row = (await session.execute(
        select(OrgPrincipal, PgAdminSubscription, ChildPackage)
        .join(ResellerProfile, ResellerProfile.id == OrgPrincipal.reseller_profile_id)
        .outerjoin(PgAdminSubscription, PgAdminSubscription.pg_username == ResellerProfile.pg_admin_username)
        .outerjoin(ChildPackage, ChildPackage.id == PgAdminSubscription.child_package_id)
        .where(
            ResellerProfile.user_id == int(buyer_id), OrgPrincipal.depth == DEPTH_TWO,
            OrgPrincipal.parent_id.in_(parent), ResellerProfile.shares_parent_package.is_(True),
        ).limit(1)
    )).first()
    if row is None:
        return None
    principal, sub, package = row
    return Membership(
        int(principal.id), package, sub.expires_at if sub is not None else None, str(principal.status) == STATUS_ACTIVE
    )


async def _has_open_request(session: AsyncSession, buyer_id: int, shop_id: int) -> bool:
    return bool(await session.scalar(
        select(ResellerApplication.id).where(
            ResellerApplication.user_id == int(buyer_id), ResellerApplication.shop_id == int(shop_id),
            ResellerApplication.status.in_(OPEN_APPLICATION_STATUSES),
        ).limit(1)
    ))


async def child_menu(
    session: AsyncSession, buyer: BotUser, shop_id: int | None, *, is_preview: bool = False, is_hidden: bool = False
) -> str | None:
    """What this customer's menu in the shop's bot offers: ``MENU_BUY`` a panel, see their own (``MENU_OWN``), or nothing.

    ``is_hidden``: the shop took the button off its menu. That stops the offer; whoever has a request or a panel keeps theirs.
    """
    if not shop_id:
        return None
    if is_preview or is_onlooker(buyer, int(shop_id)) or await refusal_for(session, buyer, int(shop_id)) is None:
        # An open request keeps its button, so it can still be paid or cancelled.
        if await _has_open_request(session, int(buyer.id), int(shop_id)):
            return MENU_BUY
        if is_hidden:
            return None
        parent = await selling_shop(session, shop_id)
        return MENU_BUY if parent is not None and await place_refusal(session, parent) is None else None
    return MENU_OWN if await membership_of(session, int(buyer.id), int(shop_id)) is not None else None


async def outlives_shop(session: AsyncSession, profile: ResellerProfile, days: int) -> bool:
    """Whether the package lasts longer than what is left of the representative's own subscription."""
    if is_payg(profile):
        return False
    ends_at = await session.scalar(
        select(PgAdminSubscription.expires_at).where(PgAdminSubscription.pg_username == profile.pg_admin_username)
    )
    return ends_at is not None and (not days or ends_at < datetime.now(timezone.utc) + timedelta(days=days))


async def _for_customer(session: AsyncSession, work: Awaitable[T], message: str) -> T:
    """Run a check; its real reason is for the representative and the log, the customer gets ``message``."""
    try:
        return await work
    except (ShareError, GroupError) as exc:
        await rollback_quiet(session)
        logger.info("a sub-representative request was refused: %s", exc)
        raise ValueError(message) from exc


async def _parent_principal_id(session: AsyncSession, profile: ResellerProfile) -> int:
    return int(await session.scalar(
        select(OrgPrincipal.id).where(OrgPrincipal.reseller_profile_id == profile.id, OrgPrincipal.depth == DEPTH_ONE)
    ) or 0)


async def _assert_new_fits(session: AsyncSession, parent: ResellerProfile, share: Share, *, except_id: int | None) -> None:
    """A free place, room for the share and the money for it; the parent stays locked until the caller commits."""
    shop_id = int(parent.user_id)
    await session.commit()  # Nothing stays open while the panel answers.
    use = await read_admin_use(session, get_pg(), str(parent.pg_admin_username))
    locked = await lock_reseller_profile(session, shop_id)
    if locked is None:
        raise ShareError(NO_PLACE)
    held = await held_for_applications(session, shop_id, except_id=except_id)
    state = await creation_state(session, await _parent_principal_id(session, locked))
    if state.refusal is not None or (state.limit != ANY_NUMBER and state.made + held.places >= state.limit):
        raise ShareError(state.refusal or NO_PLACE)
    assert_fits_room(share, await parent_room(session, locked, use, except_application=except_id))
    await share_cost(session, locked, gb=share.gb, waiting_gb=held.share.gb)


async def _renewal_hold(session: AsyncSession, family: Family, package: Share, *, except_id: int | None) -> Share:
    """What a renewal with this volume takes out of the parent's free room now; refused as the renewal would be."""
    await session.commit()  # Nothing stays open while the panel answers.
    decided = await look_ahead(
        session, family, lambda moment: new_portion(moment, package), get_pg(), application_id=except_id
    )
    total = decided.portion.total
    held = await held_for_applications(session, family.parent_shop_id, except_id=except_id)
    await share_cost(session, decided.moment.parent, gb=total.gb, paid_gb=decided.paid_gb, waiting_gb=held.share.gb)
    return Share(gb=max(0, total.gb - decided.carved.gb), users=max(0, total.users - decided.carved.users))


def _request(buyer: BotUser, shop_id: int, package: ChildPackage, hold: Share, kind: str) -> ResellerApplication:
    return ResellerApplication(
        user_id=int(buyer.id), shop_id=int(shop_id), kind=kind, child_package_id=int(package.id),
        agreed_name=package.name, agreed_gb=int(package.gb), agreed_users=int(package.users),
        agreed_days=int(package.duration_days), held_gb=hold.gb, held_users=hold.users,
        held_until=datetime.now(timezone.utc) + HOLD_TIME,
    )


async def _saved(session: AsyncSession, app: ResellerApplication, price: int) -> tuple[ResellerApplication, Order | None]:
    order = await save_application(session, app, amount=price)
    if order is None:
        # Nothing to pay, so it already waits for the representative.
        await tell_shop_waiting(session, int(app.id))
        await session.refresh(app)
    return app, order


async def open_request(
    session: AsyncSession, buyer: BotUser, shop_id: int, package_id: int, *, username: str | None = None
) -> tuple[ResellerApplication, Order | None]:
    """Ask for one of the shop's packages; the order that pays for it, or None for a free one. Commits."""
    parent = await selling_shop(session, shop_id)
    if parent is None:
        raise ValueError(SALES_CLOSED)
    if (refusal := await refusal_for(session, buyer, shop_id)) is not None:
        raise ValueError(refusal)
    await assert_no_open_application(session, int(buyer.id))
    name = await check_requested_username(session, username)
    package = await _for_customer(session, shop_package(session, shop_id, package_id), UNAVAILABLE)
    if not package.is_active:
        raise ValueError(IS_OFF)
    if package.id not in {shown.id for shown in await shown_packages(session, shop_id)}:
        raise ValueError(UNAVAILABLE)
    # Also refuses a package none of whose groups the representative has any more.
    terms = await _for_customer(session, terms_of(session, parent, package, get_pg()), UNAVAILABLE)
    await _for_customer(session, _assert_new_fits(session, parent, terms.share, except_id=None), UNAVAILABLE)
    await lock_applicant(session, int(buyer.id))
    app = _request(buyer, shop_id, package, terms.share, KIND_NEW)
    app.requested_username = name
    return await _saved(session, app, terms.price)


async def open_renewal(session: AsyncSession, buyer: BotUser, shop_id: int) -> tuple[ResellerApplication, Order | None]:
    """Pay for the next period of the package the buyer already has below this shop. Commits."""
    if await open_shop(session, shop_id) is None:
        raise ValueError(SALES_CLOSED)
    member = await membership_of(session, int(buyer.id), shop_id)
    if member is None or member.package is None or not member.is_on:
        raise ValueError(NOT_RENEWABLE)
    await assert_no_open_application(session, int(buyer.id))
    package = member.package
    family = await load_family(session, member.principal_id)
    share = Share(gb=int(package.gb), users=int(package.users))
    hold = await _for_customer(session, _renewal_hold(session, family, share, except_id=None), RENEWAL_UNAVAILABLE)
    await lock_applicant(session, int(buyer.id))
    app = _request(buyer, shop_id, package, hold, RENEWAL_APPLICATION)
    return await _saved(session, app, int(package.price))


async def application_of(session: AsyncSession, order: Order) -> ResellerApplication | None:
    """The request a shop's order pays for; None for every other order."""
    prefix, _, number = str(order.note or "").partition(":")
    if prefix != "reseller_app" or not number.isdigit() or not order.reseller_id:
        return None
    return await session.scalar(
        select(ResellerApplication).where(
            ResellerApplication.id == int(number), ResellerApplication.shop_id == int(order.reseller_id),
            ResellerApplication.order_id == int(order.id),
        ).execution_options(populate_existing=True)
    )


async def assert_payable(session: AsyncSession, order: Order) -> None:
    """Checked again right before the customer pays; the hold then starts over. Commits."""
    app = await application_of(session, order)
    if app is None or app.status != ResellerApplicationStatus.PENDING_PAYMENT.value:
        raise ValueError(NOT_OPEN)
    app_id, shop_id, share = int(app.id), int(app.shop_id or 0), Share(gb=app.agreed_gb, users=app.agreed_users)
    # A renewal goes on with a package that is not offered to others any more.
    parent = await open_shop(session, shop_id)
    package = await session.get(ChildPackage, app.child_package_id) if app.child_package_id else None
    if parent is None or package is None:
        raise ValueError(SALES_CLOSED)
    if app.kind == RENEWAL_APPLICATION:
        member = await membership_of(session, int(app.user_id), shop_id)
        if member is None:
            raise ValueError(NOT_RENEWABLE)
        family = await load_family(session, member.principal_id)
        hold = await _for_customer(session, _renewal_hold(session, family, share, except_id=app_id), RENEWAL_UNAVAILABLE)
    else:
        if not package.is_active:
            raise ValueError(IS_OFF)
        await _for_customer(session, _assert_new_fits(session, parent, share, except_id=app_id), UNAVAILABLE)
        hold = share
    kept = await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.id == app_id,
            ResellerApplication.status == ResellerApplicationStatus.PENDING_PAYMENT.value,
        )
        .values(held_gb=hold.gb, held_users=hold.users, held_until=datetime.now(timezone.utc) + HOLD_TIME)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if kept.rowcount != 1:
        raise ValueError(NOT_OPEN)
    await session.refresh(order)


async def waiting_count(session: AsyncSession, shop_id: int) -> int:
    return int(await session.scalar(
        select(func.count(ResellerApplication.id)).where(
            ResellerApplication.shop_id == int(shop_id),
            ResellerApplication.status == ResellerApplicationStatus.AWAITING_APPROVAL.value,
        )
    ) or 0)
