"""What open requests for a sub-representative keep free in a representative's package.

An unpaid request holds its volume, users and place only for ``HOLD_TIME``; once its receipt is sent or it is paid,
until it is decided. One being carried out holds them until its records exist, so nothing is counted twice.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import Text, and_, cast, exists, func, literal, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Order,
    OrderStatus,
    OrgPrincipal,
    OrgPrincipalProvision,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerProfile,
)
from app.services.child_packages import PackageTerms
from app.services.representative_shares import Share, ShareError

HOLD_TIME = timedelta(minutes=30)
NOT_OPEN = "این درخواست دیگر باز نیست"
KIND_NEW = "new"
_PAID_OR_IN_REVIEW = (
    OrderStatus.AWAITING_APPROVAL.value, OrderStatus.PAID.value, OrderStatus.DELIVERING.value, OrderStatus.DELIVERED.value,
)


@dataclass(frozen=True, slots=True)
class Held:
    share: Share
    # New sub-representatives among them.
    places: int


@dataclass(frozen=True, slots=True)
class Agreed:
    """What one request bought; it is given even if the package was changed since."""

    application_id: int
    buyer_id: int
    package_id: int
    share: Share
    duration_days: int
    price: int

    def over(self, terms: PackageTerms) -> PackageTerms:
        """The package's present groups and permissions with the agreed volume, time and price."""
        return replace(terms, share=self.share, duration_days=self.duration_days, price=self.price)


def application_key(application_id: int) -> str:
    """The idempotency key of the creation that belongs to this request."""
    return f"app-{int(application_id)}"


def _records_exist() -> object:
    """The creation of this request is already recorded, and its share counts by itself."""
    parent, profile = OrgPrincipal, ResellerProfile
    return exists(
        select(OrgPrincipalProvision.id)
        .join(parent, parent.id == OrgPrincipalProvision.created_by_principal_id)
        .join(profile, profile.id == parent.reseller_profile_id)
        .where(
            profile.user_id == ResellerApplication.shop_id,
            OrgPrincipalProvision.idempotency_key
            == literal("l2:") + cast(parent.id, Text) + literal(":app-") + cast(ResellerApplication.id, Text),
        )
    )


async def held_for_applications(session: AsyncSession, shop_id: int, *, except_id: int | None = None) -> Held:
    """Everything open requests to this shop hold now, without the request that is being checked itself."""
    app, status = ResellerApplication, ResellerApplicationStatus
    query = (
        select(
            func.coalesce(func.sum(app.held_gb), 0), func.coalesce(func.sum(app.held_users), 0),
            func.count().filter(app.kind == KIND_NEW),
        )
        .select_from(app).outerjoin(Order, Order.id == app.order_id)
        .where(app.shop_id == int(shop_id), or_(
            app.status == status.AWAITING_APPROVAL.value,
            and_(app.status == status.PROVISIONING.value, ~_records_exist()),
            and_(app.status == status.PENDING_PAYMENT.value, or_(
                app.held_until > datetime.now(timezone.utc), Order.status.in_(_PAID_OR_IN_REVIEW),
            )),
        ))
    )
    if except_id is not None:
        query = query.where(app.id != int(except_id))
    gb, users, places = (await session.execute(query)).one()
    return Held(Share(gb=int(gb), users=int(users)), int(places))


async def lock_carried_out(session: AsyncSession, application_id: int) -> None:
    """Keep a request claimed until the caller commits; ``ShareError`` when it was decided meanwhile.

    Otherwise a slow creation could still write its records after the request was given back and refunded.
    """
    status = await session.scalar(
        select(ResellerApplication.status).where(ResellerApplication.id == int(application_id)).with_for_update()
    )
    if status != ResellerApplicationStatus.PROVISIONING.value:
        raise ShareError(NOT_OPEN)


async def mark_carried_out(session: AsyncSession, application_id: int) -> bool:
    """Close a request that was carried out; False when it was closed before. The caller commits."""
    done = await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.id == int(application_id),
            ResellerApplication.status == ResellerApplicationStatus.PROVISIONING.value,
        )
        .values(status=ResellerApplicationStatus.APPROVED.value, last_error=None)
        .execution_options(synchronize_session=False)
    )
    return done.rowcount == 1
