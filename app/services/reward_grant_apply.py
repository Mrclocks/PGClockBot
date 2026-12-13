"""Putting a gift on the service the customer chose, without ever granting it twice.

1. Checks: the grant is the customer's, usable and not expired; the service is theirs, in the
   grant's shop, on the panel, not frozen, held or unlimited in the gift's kind.
2. Claim: under the service's mutation lock, with no quota change of that service pending, the
   grant moves ``available -> applying`` with its target and attempt number, and that commits
   before the panel is called. The partial unique index allows one gift in flight per service, and
   ``lock_service_mutation`` keeps renewals and packs off the service meanwhile.
3. The gift is applied like a pack (shop ceiling, PAYG charge, panel write), keyed by grant and
   attempt. Success seals ``applied``. A failure known to come before the write, or a panel refusal,
   returns the grant to ``available``. A write that may have reached the panel leaves it in
   ``review`` for staff; it is never repeated or returned blindly.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RewardGrant, UserService
from app.services.account_hold_guard import assert_service_not_held
from app.services.db_safe import rollback_quiet
from app.services.referral_gift_settings import KIND_DURATION, KIND_VOLUME
from app.services.reward_grants import GrantStatus, customer_grant, is_service_grant
from app.services.service_addons import PanelWriteUnknown, apply_gift_to_service
from app.services.service_freeze_guard import assert_not_frozen
from app.services.service_mutation_guard import assert_service_on_panel, assert_service_quota_available
from app.services.service_scope import service_shop_id, shop_services_clause

logger = logging.getLogger(__name__)

SERVICE_CHOICES_LIMIT = 10
LINKED_REMARK = "linked"
REVIEW_MESSAGE = "نتیجهٔ اعمال هدیه روی سرویس معلوم نشد؛ پشتیبانی آن را بررسی می‌کند و هدیه دوباره اعمال نمی‌شود."
RETRY_MESSAGE = "اعمال هدیه ممکن نشد؛ هدیه سر جایش است، کمی بعد دوباره تلاش کنید."
SERVICE_GIFT_REFUSAL = "این هدیه یک سرویس تازه است؛ آن را با «دریافت سرویس» بگیرید"
BUSY_MESSAGE = "تغییر دیگری برای این سرویس در حال انجام یا بررسی است"
STATUS_REFUSALS: dict[str, str] = {
    GrantStatus.PENDING: "این هدیه هنوز در دورهٔ انتظار است",
    GrantStatus.APPLYING: "این هدیه در حال اعمال است",
    GrantStatus.REVIEW: "اعمال این هدیه در حال بررسی پشتیبانی است",
    GrantStatus.APPLIED: "این هدیه قبلاً استفاده شده است",
    GrantStatus.EXPIRED: "مهلت استفاده از این هدیه تمام شده است",
    GrantStatus.CANCELLED: "این هدیه لغو شده است",
}


class GiftInReview(ValueError):
    """The panel may have applied the gift; staff decide, the customer sees ``REVIEW_MESSAGE``."""


def service_takes_gift(service: UserService, kind: str) -> bool:
    """False when the cached quota shows the service unlimited in the gift's kind (the panel re-checks)."""
    if service.quota_synced_at is None:
        return True
    if kind == KIND_VOLUME:
        return int(service.quota_data_limit_bytes or 0) > 0
    if kind == KIND_DURATION:
        return service.quota_expire_at is not None
    return False


async def usable_services(session: AsyncSession, grant: RewardGrant) -> list[UserService]:
    """The customer's services in the grant's shop that can take it, newest first."""
    rows = await session.scalars(
        select(UserService)
        .where(
            UserService.bot_user_id == int(grant.user_id),
            shop_services_clause(grant.shop_id),
            UserService.pg_user_id.is_not(None),
            UserService.is_cancelled.is_(False),
            UserService.cancellation_pending.is_(False),
            UserService.panel_missing_at.is_(None),
        )
        .order_by(UserService.id.desc())
        .limit(SERVICE_CHOICES_LIMIT)
    )
    return [s for s in rows.all() if (s.remark or "").strip() != LINKED_REMARK and service_takes_gift(s, grant.kind)]


def assert_grant_usable(grant: RewardGrant, now: datetime) -> None:
    if grant.status != GrantStatus.AVAILABLE:
        raise ValueError(STATUS_REFUSALS.get(grant.status, "این هدیه قابل استفاده نیست"))
    if grant.expires_at <= now:
        raise ValueError(STATUS_REFUSALS[GrantStatus.EXPIRED])


async def _checked_service(session: AsyncSession, grant: RewardGrant, service_id: int) -> UserService:
    service = await session.get(UserService, int(service_id))
    if service is None or int(service.bot_user_id) != int(grant.user_id):
        raise ValueError("سرویس پیدا نشد")
    if not service.pg_user_id or service.is_cancelled or service.cancellation_pending:
        raise ValueError("این سرویس هدیه نمی‌پذیرد")
    if (service.remark or "").strip() == LINKED_REMARK:
        raise ValueError("سرویس متصل‌شده فقط مشاهده است؛ هدیه روی آن اعمال نمی‌شود")
    assert_service_on_panel(service)
    if await service_shop_id(session, service) != grant.shop_id:
        raise ValueError("سرویس این فروشگاه نیست")
    await assert_not_frozen(session, int(service.id))
    await assert_service_not_held(session, int(service.id))
    if not service_takes_gift(service, grant.kind):
        unit = "حجم" if grant.kind == KIND_VOLUME else "زمان"
        raise ValueError(f"این سرویس {unit} نامحدود دارد؛ سرویس دیگری انتخاب کنید")
    return service


async def _claim(session: AsyncSession, grant: RewardGrant, service: UserService, now: datetime) -> int:
    """Move the grant to ``applying`` for ``service`` and commit; returns the attempt number."""
    grant_id = int(grant.id)
    try:
        # Takes the service row lock and refuses while a renewal, pack or gift is pending on it.
        await assert_service_quota_available(session, int(service.id))
        attempt = await session.scalar(
            update(RewardGrant)
            .where(
                RewardGrant.id == grant_id, RewardGrant.user_id == int(grant.user_id),
                RewardGrant.status == str(GrantStatus.AVAILABLE), RewardGrant.expires_at > now,
            )
            .values(status=str(GrantStatus.APPLYING), target_service_id=int(service.id),
                    attempts=RewardGrant.attempts + 1, apply_started_at=now, review_note=None)
            .returning(RewardGrant.attempts)
            .execution_options(synchronize_session=False)
        )
    except IntegrityError:
        await session.rollback()
        raise ValueError(BUSY_MESSAGE) from None
    except ValueError:
        await session.rollback()
        raise
    if attempt is None:
        await session.rollback()
        raise ValueError("این هدیه دیگر قابل استفاده نیست")
    await session.commit()
    return int(attempt)


async def _settle(session: AsyncSession, grant_id: int, *, to: GrantStatus, **values: object) -> None:
    """Move an ``applying`` grant on; only the run that claimed it gets here."""
    await session.execute(
        update(RewardGrant)
        .where(RewardGrant.id == int(grant_id), RewardGrant.status == str(GrantStatus.APPLYING))
        .values(status=str(to), **values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def apply_grant(
    session: AsyncSession, *, user_id: int, shop_id: int | None, grant_id: int, service_id: int,
    now: datetime | None = None,
) -> RewardGrant:
    """Put the customer's grant on their service; raises ``ValueError`` with a message safe to show.

    A repeated tap after success returns the applied grant without touching the panel again.
    """
    now = now or datetime.now(timezone.utc)
    grant = await customer_grant(session, user_id=user_id, shop_id=shop_id, grant_id=grant_id)
    if is_service_grant(grant):
        raise ValueError(SERVICE_GIFT_REFUSAL)
    if grant.status == GrantStatus.APPLIED and grant.target_service_id == int(service_id):
        return grant
    assert_grant_usable(grant, now)
    service = await _checked_service(session, grant, service_id)
    # Plain values: the claim commits, and expired attributes cannot load lazily in async code.
    gift_id, kind, amount, gift_shop = int(grant.id), str(grant.kind), int(grant.amount), grant.shop_id
    target_id = int(service.id)
    attempt = await _claim(session, grant, service, now)
    try:
        service = await session.get(UserService, target_id, populate_existing=True)
        await apply_gift_to_service(
            session, service, kind=kind, amount=amount, shop_id=gift_shop, change_key=f"gift:{gift_id}:{attempt}",
        )
    except PanelWriteUnknown:
        logger.warning("gift outcome unknown, sent to review grant=%s service=%s", gift_id, target_id, exc_info=True)
        await rollback_quiet(session)
        await _settle(session, gift_id, to=GrantStatus.REVIEW, review_note="نتیجهٔ نوشتن روی پنل نامعلوم ماند")
        raise GiftInReview(REVIEW_MESSAGE) from None
    except Exception as exc:
        # Raised before the panel write, or refused by the panel: nothing was granted.
        await rollback_quiet(session)
        await _settle(session, gift_id, to=GrantStatus.AVAILABLE, target_service_id=None, apply_started_at=None)
        if isinstance(exc, ValueError):
            raise
        logger.warning("gift not applied grant=%s service=%s", gift_id, target_id, exc_info=True)
        raise ValueError(RETRY_MESSAGE) from None
    await _settle(session, gift_id, to=GrantStatus.APPLIED, resolved_at=now)
    return await customer_grant(session, user_id=user_id, shop_id=shop_id, grant_id=gift_id)
