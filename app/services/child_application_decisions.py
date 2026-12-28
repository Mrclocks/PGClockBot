"""Approve, reject and finish requests to become (or renew as) a sub-representative of a shop.

A request is claimed before anything is made, so two approvals, or an approval and a refund, never both happen. A
definite refusal gives the request back with its reason; while PasarGuard's answer is unknown it stays claimed, is
neither refunded nor repeated, and ``settle_applications`` closes it once the outcome is known.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    ChildPackage,
    Order,
    OrgPrincipal,
    OrgPrincipalProvision,
    Payment,
    PaymentStatus,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerProfile,
)
from app.services import child_application_notices as notices
from app.services.child_application_holds import NOT_OPEN, Agreed, application_key, mark_carried_out
from app.services.child_applications import membership_of
from app.services.child_packages import own_profile
from app.services.child_sales import is_automatic
from app.services.db_safe import rollback_quiet
from app.services.org_principals import DEPTH_ONE
from app.services.pasarguard import get_pg
from app.services.prepaid_shares import Purchase, price_for_children
from app.services.principal_child_provisioning import (
    Level2ProvisionRequest,
    provision_level2_child,
    scoped_idempotency_key,
)
from app.services.redact import user_safe_error
from app.services.representative_access import renew_password
from app.services.representative_child_renewal import renew_child
from app.services.representative_creation import STATUS_PENDING, ChildProvisionError
from app.services.representative_groups import GroupError
from app.services.representative_share_changes import load_family
from app.services.representative_shares import Share, ShareError
from app.services.resellers import PROVISION_LEASE, RENEWAL_APPLICATION, reject_application
from app.services.shop_usernames import generate_shop_username, load_shop_username_affixes

logger = logging.getLogger(__name__)

BATCH = 20
NOT_YOURS = "این درخواست پیدا نشد"
IN_PROGRESS = "این درخواست همین حالا در حال انجام است؛ چند دقیقه بعد دوباره ببینید"
PACKAGE_GONE = "پلن این درخواست دیگر وجود ندارد؛ درخواست را رد کنید تا پول برگردد"
CHILD_GONE = "این شخص دیگر زیرمجموعهٔ شما نیست؛ درخواست را رد کنید تا پول برگردد"
NOT_FINISHED = "کار نیمه‌تمام ماند و چیزی ساخته نشد؛ دوباره تأیید کنید"
SHOP_NOT_READY = "حساب نمایندگی شما الان آمادهٔ این کار نیست؛ از صفحهٔ درخواست‌ها تأیید کنید"
PAID_BY_RECEIPT = "رسید این پرداخت را کسی تأیید نکرده است؛ خودتان تأیید کنید"

# Refusals after which nothing exists on the panel and nothing is charged.
_REFUSED = (ChildProvisionError, ShareError, GroupError)


@dataclass(frozen=True, slots=True)
class Decision:
    """How an approval ended; not ``is_done`` while PasarGuard has not confirmed it."""

    application_id: int
    is_done: bool


async def shop_application(session: AsyncSession, shop_id: int, application_id: object) -> ResellerApplication:
    """A request made to exactly this shop; ``ValueError`` otherwise."""
    found = None
    if isinstance(application_id, int) and not isinstance(application_id, bool):
        found = await session.scalar(
            select(ResellerApplication).where(
                ResellerApplication.id == application_id, ResellerApplication.shop_id == int(shop_id)
            ).execution_options(populate_existing=True)
        )
    if found is None:
        raise ValueError(NOT_YOURS)
    return found


async def _claim(session: AsyncSession, app: ResellerApplication, reviewer_tg: int | None) -> None:
    claimed = await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.id == app.id,
            ResellerApplication.status == ResellerApplicationStatus.AWAITING_APPROVAL.value,
        )
        .values(
            status=ResellerApplicationStatus.PROVISIONING.value, reviewed_by=reviewer_tg, last_error=None,
            updated_at=datetime.now(timezone.utc),
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if claimed.rowcount != 1:
        await session.refresh(app)
        raise ValueError(IN_PROGRESS if app.status == ResellerApplicationStatus.PROVISIONING.value else NOT_OPEN)


async def _give_back(session: AsyncSession, application_id: int, reason: str) -> None:
    """A claimed request waits for a decision again, with why it was not carried out."""
    await rollback_quiet(session)
    await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.id == application_id,
            ResellerApplication.status == ResellerApplicationStatus.PROVISIONING.value,
        )
        .values(status=ResellerApplicationStatus.AWAITING_APPROVAL.value, last_error=reason[:300])
        .execution_options(synchronize_session=False)
    )
    await session.commit()


def _agreed(app: ResellerApplication, price: int) -> Agreed:
    if app.child_package_id is None:
        raise ShareError(PACKAGE_GONE)
    return Agreed(
        application_id=int(app.id), buyer_id=int(app.user_id), package_id=int(app.child_package_id),
        share=Share(gb=int(app.agreed_gb), users=int(app.agreed_users)), duration_days=int(app.agreed_days), price=price,
    )


async def _price_paid(session: AsyncSession, app: ResellerApplication) -> int:
    order = await session.get(Order, app.order_id) if app.order_id else None
    return int(order.amount or 0) if order is not None else 0


async def cost_of(session: AsyncSession, profile: ResellerProfile, app: ResellerApplication) -> int:
    """What a PAYG representative pays for the volume of this request; 0 for a fixed package."""
    return await price_for_children(session, profile) * int(app.agreed_gb)


async def _create(
    session: AsyncSession, staff: Mapping[str, Any], app: ResellerApplication, agreed: Agreed, expected: int | None
) -> bool:
    """Make the sub-representative and send its login; False while PasarGuard has not confirmed it."""
    async def make(name: str) -> Any:
        return await provision_level2_child(session, staff, Level2ProvisionRequest(
            pg_username=name, idempotency_key=application_key(agreed.application_id), expected_amount=expected, agreed=agreed,
        ))

    async def free_name() -> str:
        return await generate_shop_username(session, affixes=await load_shop_username_affixes(session))

    wished = app.requested_username
    try:
        result = await make(wished or await free_name())
    except ChildProvisionError as exc:
        # Taken since it was asked for: the buyer paid, so it goes on with another one.
        if not wished or exc.code != "pg_username_taken":
            raise
        await rollback_quiet(session)
        result = await make(await free_name())
    if result.pending:
        return False
    login = (result.pg_username, result.password) if result.password else None
    await _finish_created(session, agreed.application_id, int(result.principal.id), login)
    return True


async def _finish_created(
    session: AsyncSession, application_id: int, principal_id: int, login: tuple[str, str] | None
) -> None:
    """Close the request of a confirmed creation and send the login once."""
    done = await mark_carried_out(session, application_id)
    await session.commit()
    if not done:
        return
    if login is None:
        # The first password went with the process that made it.
        login = await renew_password(session, principal_id)
    app = await session.get(ResellerApplication, application_id, populate_existing=True)
    await notices.tell_created(session, app, login)


async def _renew(session: AsyncSession, app: ResellerApplication, agreed: Agreed, expected: int | None) -> None:
    member = await membership_of(session, int(app.user_id), int(app.shop_id or 0))
    if member is None:
        raise ShareError(CHILD_GONE)
    family = await load_family(session, member.principal_id)
    package = await session.scalar(
        select(ChildPackage).where(ChildPackage.id == agreed.package_id, ChildPackage.owner_shop_id == family.parent_shop_id)
    )
    if package is None:
        raise ShareError(PACKAGE_GONE)
    generation = await _generation(session, family.child_admin)
    done = await renew_child(
        session, family, package, generation=generation, pg=get_pg(), purchase=Purchase(expected), agreed=agreed
    )
    await session.refresh(app)  # Who approved it was written by the claim.
    await notices.tell_renewed(session, app, done)


async def _generation(session: AsyncSession, pg_username: str) -> int:
    from app.services.pg_admin_subscription import get_subscription  # it reaches this layer through its notices

    sub = await get_subscription(session, pg_username)
    return int(sub.renew_generation or 0) if sub is not None else 0


async def _carry_out(
    session: AsyncSession, staff: Mapping[str, Any], app: ResellerApplication, *, expected: int | None, reviewer_tg: int | None
) -> Decision:
    application_id = int(app.id)
    await _claim(session, app, reviewer_tg)
    try:
        agreed = _agreed(app, await _price_paid(session, app))
        if app.kind == RENEWAL_APPLICATION:
            await _renew(session, app, agreed, expected)
            return Decision(application_id, True)
        return Decision(application_id, await _create(session, staff, app, agreed, expected))
    except _REFUSED as exc:
        await _give_back(session, application_id, str(exc))
        raise ValueError(str(exc)) from exc
    except Exception:
        # The outcome is unknown: it stays claimed and the scheduler settles it.
        logger.exception("carrying out sub-representative request=%s ended unknown", application_id)
        await rollback_quiet(session)
        return Decision(application_id, False)


async def approve(
    session: AsyncSession, staff: Mapping[str, Any] | None, application_id: int, *,
    expected_amount: int | None = None, reviewer_tg: int | None = None,
) -> Decision:
    """Approve a request to the signed-in representative; ``expected_amount`` is the cost a PAYG one was shown."""
    profile = await own_profile(session, staff)
    app = await shop_application(session, int(profile.user_id), application_id)
    return await _carry_out(session, dict(staff or {}), app, expected=expected_amount, reviewer_tg=reviewer_tg)


async def reject(
    session: AsyncSession, staff: Mapping[str, Any] | None, application_id: int, *, reviewer_tg: int | None = None
) -> int:
    """Refuse a request to the signed-in representative; what was paid returns to the buyer's wallet in this shop."""
    profile = await own_profile(session, staff)
    app = await shop_application(session, int(profile.user_id), application_id)
    if app.status == ResellerApplicationStatus.PROVISIONING.value:
        raise ValueError(IN_PROGRESS)
    refunded = await reject_application(session, app, reviewer_tg=reviewer_tg)
    await notices.tell_rejected(session, app, refunded)
    return refunded


async def _is_sure(session: AsyncSession, order: Order) -> bool:
    """No receipt, or one a person approved: a receipt accepted by a rule may still turn out to be false."""
    unseen = await session.scalar(
        select(Payment.id).where(
            Payment.order_id == int(order.id), Payment.status == PaymentStatus.APPROVED.value,
            Payment.reviewed_by.is_(None), Payment.receipt_at.is_not(None) | Payment.receipt_file_id.is_not(None),
        ).limit(1)
    )
    return unseen is None


async def _owner_staff(session: AsyncSession, shop_id: int) -> dict[str, Any] | None:
    from app.services.representative_unification import shop_owner_staff  # it reaches the bot layer at import time

    owner = await session.get(BotUser, shop_id)
    return await shop_owner_staff(session, owner, is_reseller_bot=True, reseller_owner_id=shop_id)


async def carry_out_paid(session: AsyncSession, app: ResellerApplication, order: Order) -> None:
    """After the payment: do it at once where the shop allows that, else show the shop what waits.

    A renewal only repeats what the shop agreed to before, so it never waits when the payment is sure.
    """
    if app.status != ResellerApplicationStatus.AWAITING_APPROVAL.value or not app.shop_id:
        return
    shop_id, application_id = int(app.shop_id), int(app.id)
    if app.kind == RENEWAL_APPLICATION or await is_automatic(session, shop_id):
        if await _is_sure(session, order):
            await _try_alone(session, app, shop_id)
            await session.refresh(app)
        else:
            app.last_error = PAID_BY_RECEIPT
            await session.commit()
    if app.status == ResellerApplicationStatus.AWAITING_APPROVAL.value:
        await notices.tell_shop_waiting(session, application_id)
    # A refusal or a failed notice rolled back, which leaves both unreadable for the caller.
    await session.refresh(app)
    await session.refresh(order)


async def _try_alone(session: AsyncSession, app: ResellerApplication, shop_id: int) -> None:
    application_id = int(app.id)
    try:
        staff = await _owner_staff(session, shop_id)
        profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
        if staff is None or profile is None:
            raise ValueError(SHOP_NOT_READY)
        await _carry_out(session, staff, app, expected=await cost_of(session, profile, app), reviewer_tg=None)
    except Exception as exc:  # noqa: BLE001 - the payment stands; the request is left for the representative
        logger.warning("automatic sub-representative request=%s was refused", application_id, exc_info=True)
        await rollback_quiet(session)
        await session.execute(
            update(ResellerApplication)
            .where(
                ResellerApplication.id == application_id,
                ResellerApplication.status == ResellerApplicationStatus.AWAITING_APPROVAL.value,
            )
            .values(last_error=user_safe_error(exc)[:300]).execution_options(synchronize_session=False)
        )
        await session.commit()


async def _provision_of(session: AsyncSession, app: ResellerApplication) -> OrgPrincipalProvision | None:
    parent_id = await session.scalar(
        select(OrgPrincipal.id).join(ResellerProfile, ResellerProfile.id == OrgPrincipal.reseller_profile_id)
        .where(ResellerProfile.user_id == app.shop_id, OrgPrincipal.depth == DEPTH_ONE)
    )
    if parent_id is None:
        return None
    return await session.scalar(select(OrgPrincipalProvision).where(
        OrgPrincipalProvision.idempotency_key == scoped_idempotency_key(int(parent_id), application_key(int(app.id)))
    ))


async def _settle_one(session: AsyncSession, application_id: int) -> bool:
    """Close or give back one claimed request whose caller is gone; False while its outcome is still open."""
    # Locked first: a creation still running cannot write its records after they were looked for.
    app = await session.scalar(
        select(ResellerApplication).where(
            ResellerApplication.id == application_id,
            ResellerApplication.status == ResellerApplicationStatus.PROVISIONING.value,
        ).with_for_update(skip_locked=True)
    )
    if app is None:
        return False
    provision = await _provision_of(session, app)
    if provision is not None and provision.status == STATUS_PENDING:
        return False
    if provision is not None:
        await _finish_created(session, application_id, int(provision.principal_id), None)
        return True
    await _give_back_locked(session, app)
    await notices.tell_shop_waiting(session, application_id)
    return True


async def _give_back_locked(session: AsyncSession, app: ResellerApplication) -> None:
    app.status, app.last_error = ResellerApplicationStatus.AWAITING_APPROVAL.value, NOT_FINISHED
    await session.commit()


async def settle_applications(session_factory: Callable[[], Any]) -> int:
    """Scheduler pass over requests claimed longer than ``PROVISION_LEASE`` ago; how many were settled."""
    async with session_factory() as session:
        ids = list(await session.scalars(
            select(ResellerApplication.id).where(
                ResellerApplication.shop_id.is_not(None),
                ResellerApplication.status == ResellerApplicationStatus.PROVISIONING.value,
                ResellerApplication.updated_at < datetime.now(timezone.utc) - PROVISION_LEASE,
            ).order_by(ResellerApplication.id).limit(BATCH)
        ))
    settled = 0
    for application_id in ids:
        async with session_factory() as session:
            try:
                settled += await _settle_one(session, int(application_id))
            except Exception:
                logger.exception("settling sub-representative request=%s failed", application_id)
    return settled
