"""Gifts of volume, days or a whole service that wait in a customer's «هدیه‌های من» until used.

A volume or days gift goes on a service the customer picks (``reward_grant_apply``); a service gift
becomes a new service of its plan through a zero-amount order (``service_gift_delivery``).

A grant is issued once per event (unique ``issue_key``) and moves only by atomic status claims:

    pending ──(hold passed)──> available ──(customer picks a service)──> applying ──> applied
       │                          │                                       │
       └──> cancelled <───────────┘ (purchase voided or cancelled)        └──> review (panel outcome unknown)
                                  └──(deadline passed)──> expired

Issuing only writes rows, so it is cheap to run right after a delivery. Applying, which calls the
panel, lives in ``reward_grant_apply``.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RewardGrant, UserService
from app.py_compat import StrEnum
from app.services.cancellation_refund import period_order_ids
from app.services.customer_notice_buttons import customer_notice_markup
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.gift_plans import gift_plan
from app.services.numbers import to_fa_digits
from app.services.referral_gift_settings import KIND_SERVICE, KIND_UNITS
from app.services.service_cancellation_settings import CANCEL_BOUNDS, ENABLED_KEY, WINDOW_DAYS_KEY
from app.services.users import get_setting
from app.services.wallet_notices import send_wallet_notices

logger = logging.getLogger(__name__)

BATCH = 500
CUSTOMER_LIST_LIMIT = 20

SOURCE_INVITER = "referral_inviter"
SOURCE_INVITEE = "referral_invitee"
SOURCE_CASHBACK = "cashback"
SOURCE_WHEEL = "lucky_wheel"
SOURCE_CLUB = "club_reward"
SOURCE_LABELS: dict[str, str] = {
    SOURCE_INVITER: "دعوت از دوست",
    SOURCE_INVITEE: "هدیهٔ خوش‌آمد دعوت",
    SOURCE_CASHBACK: "کش‌بک خرید",
    SOURCE_WHEEL: "چرخ شانس",
    SOURCE_CLUB: "جایزهٔ باشگاه",
}


class GrantStatus(StrEnum):
    PENDING = "pending"
    AVAILABLE = "available"
    APPLYING = "applying"
    APPLIED = "applied"
    REVIEW = "review"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


STATUS_LABELS: dict[str, str] = {
    GrantStatus.PENDING: "در انتظار",
    GrantStatus.AVAILABLE: "آمادهٔ استفاده",
    GrantStatus.APPLYING: "در حال اعمال",
    GrantStatus.APPLIED: "اعمال‌شده",
    GrantStatus.REVIEW: "نیاز به بررسی",
    GrantStatus.EXPIRED: "منقضی",
    GrantStatus.CANCELLED: "لغوشده",
}
# What «هدیه‌های من» lists: gifts the customer can still use or is waiting for.
OPEN_STATUSES: tuple[str, ...] = (
    GrantStatus.PENDING, GrantStatus.AVAILABLE, GrantStatus.APPLYING, GrantStatus.REVIEW,
)


@dataclass(frozen=True, slots=True)
class GrantRequest:
    shop_id: int | None
    user_id: int
    source: str
    issue_key: str
    kind: str
    amount: int
    available_at: datetime
    expires_at: datetime
    source_order_id: int | None = None
    source_user_id: int | None = None
    source_rule_id: int | None = None
    # A prize the customer already paid for (points, a spin) is usable at once; nothing can undo it.
    available_now: bool = False
    # A service gift's plan (``kind`` service), checked by the caller with ``gift_plans.gift_plan``.
    plan_id: int | None = None
    plan_name: str | None = None


@dataclass(frozen=True, slots=True)
class GiftTerms:
    """What a configured gift gives: a kind and amount, and for a service gift its checked plan."""

    kind: str
    amount: int
    plan_id: int | None = None
    plan_name: str | None = None


async def gift_terms(session: AsyncSession, shop_id: int | None, kind: str, amount: int) -> GiftTerms | None:
    """The terms of a gift set up as ``kind``/``amount`` (a service gift's amount is its plan id);
    None when its plan can no longer be given, so the event is skipped instead of failing."""
    if kind != KIND_SERVICE:
        return GiftTerms(kind, int(amount))
    try:
        plan = await gift_plan(session, shop_id, int(amount))
    except ValueError:
        logger.warning("service gift skipped, plan unavailable shop=%s plan=%s", shop_id, amount)
        return None
    return GiftTerms(KIND_SERVICE, 1, plan.plan_id, plan.name)


async def hold_with_cancel_window(session: AsyncSession, shop_id: int | None, hours: int) -> int:
    """``hours``, or the shop's cancellation window when longer: a gift is never usable while its
    purchase can still be cancelled."""
    enabled = str(await get_setting(session, ENABLED_KEY, "1", reseller_id=shop_id or 0) or "1")
    if enabled.strip().lower() not in {"1", "true", "on", "yes"}:
        return hours
    raw = str(await get_setting(session, WINDOW_DAYS_KEY, "0", reseller_id=shop_id or 0) or "0")
    low, high = CANCEL_BOUNDS[WINDOW_DAYS_KEY]
    try:
        window_days = min(max(int(raw.strip()), low), high)
    except ValueError:
        window_days = 0
    return max(hours, window_days * 24)


def shop_clause(shop_id: int | None) -> ColumnElement[bool]:
    return RewardGrant.shop_id.is_(None) if shop_id is None else RewardGrant.shop_id == int(shop_id)


def grant_amount_label(grant: RewardGrant) -> str:
    """«۵ گیگابایت», «۷ روز» or «سرویس <plan>»."""
    if grant.kind == KIND_SERVICE:
        return f"سرویس {grant.plan_name or 'هدیه'}"
    return f"{to_fa_digits(int(grant.amount))} {KIND_UNITS.get(grant.kind, '')}".strip()


def is_service_grant(grant: RewardGrant) -> bool:
    return grant.kind == KIND_SERVICE


async def issue_grant(session: AsyncSession, request: GrantRequest) -> RewardGrant | None:
    """Add the grant unless one with its key exists; the caller commits. ``None`` when it already existed."""
    if request.amount <= 0:
        return None
    grant = RewardGrant(
        shop_id=request.shop_id, user_id=int(request.user_id), source=request.source,
        source_order_id=request.source_order_id, source_user_id=request.source_user_id,
        source_rule_id=request.source_rule_id, issue_key=request.issue_key, kind=request.kind, amount=int(request.amount),
        plan_id=request.plan_id, plan_name=request.plan_name,
        status=str(GrantStatus.AVAILABLE if request.available_now else GrantStatus.PENDING),
        available_at=request.available_at, expires_at=request.expires_at,
    )
    try:
        async with session.begin_nested():
            session.add(grant)
            await session.flush()
    except IntegrityError:
        # The event was already rewarded (a repeated delivery hook or a concurrent run).
        return None
    return grant


async def _claim(session: AsyncSession, grant_id: int, *, frm: GrantStatus, to: GrantStatus) -> bool:
    result = await session.execute(
        update(RewardGrant)
        .where(RewardGrant.id == int(grant_id), RewardGrant.status == str(frm))
        .values(status=str(to))
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def mature_grants(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Make every grant whose hold has passed usable, once each, and tell its owner."""
    now = now or datetime.now(timezone.utc)
    due_ids = list((await session.scalars(
        select(RewardGrant.id)
        .where(RewardGrant.status == str(GrantStatus.PENDING), RewardGrant.available_at <= now)
        .order_by(RewardGrant.id).limit(BATCH)
    )).all())
    ready: list[int] = []
    for grant_id in due_ids:
        try:
            if await _claim(session, int(grant_id), frm=GrantStatus.PENDING, to=GrantStatus.AVAILABLE):
                await session.commit()
                ready.append(int(grant_id))
        except Exception:  # noqa: BLE001 - per-row isolation in a background job; the row stays pending
            logger.warning("reward grant maturity failed grant=%s", grant_id, exc_info=True)
            await rollback_quiet(session)
    if ready:
        await notify_available(session, ready)
    return len(ready)


async def expire_grants(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Close unused grants past their deadline; one bounded statement per run."""
    now = now or datetime.now(timezone.utc)
    due = (
        select(RewardGrant.id)
        .where(RewardGrant.status == str(GrantStatus.AVAILABLE), RewardGrant.expires_at <= now)
        .order_by(RewardGrant.id).limit(BATCH)
        .scalar_subquery()
    )
    result = await session.execute(
        update(RewardGrant)
        .where(RewardGrant.id.in_(due), RewardGrant.status == str(GrantStatus.AVAILABLE))
        .values(status=str(GrantStatus.EXPIRED), resolved_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return int(result.rowcount or 0)


def available_text(grant: RewardGrant) -> str:
    source = SOURCE_LABELS.get(grant.source, "هدیه")
    how = ("آن را از «هدیه‌های من» دریافت کنید." if is_service_grant(grant)
           else "از «هدیه‌های من» سرویسی را که می‌خواهید انتخاب کنید.")
    return (
        f"🎁 <b>هدیهٔ {html.escape(grant_amount_label(grant))}</b> آمادهٔ استفاده است\n"
        f"بابت {html.escape(source)}. {how}\n"
        f"مهلت استفاده تا {html.escape(to_fa_digits(format_date(grant.expires_at)))}"
    )


async def notify_available(session: AsyncSession, grant_ids: list[int]) -> None:
    """Tell each owner once, after the grants committed; notices are optional."""
    grants = list(await session.scalars(
        select(RewardGrant).where(RewardGrant.id.in_(grant_ids)).order_by(RewardGrant.id)
        .execution_options(populate_existing=True)
    ))
    by_shop: dict[int | None, list[tuple[int, str]]] = {}
    for grant in grants:
        by_shop.setdefault(grant.shop_id, []).append((int(grant.user_id), available_text(grant)))
    markup = customer_notice_markup(gifts=True)
    for shop_id, notices in by_shop.items():
        try:
            await send_wallet_notices(session, shop_id, notices, markup=markup)
        except Exception:  # noqa: BLE001 - notices are optional; the grants are already usable
            logger.warning("reward grant notices failed shop=%s", shop_id, exc_info=True)


async def cancel_order_grants(
    session: AsyncSession, order_ids: list[int], *, reason: str, now: datetime | None = None
) -> int:
    """Cancel the unused grants an order earned; a grant already on a service keeps it.

    Safe to call twice: only ``pending`` and ``available`` grants move.
    """
    if not order_ids:
        return 0
    now = now or datetime.now(timezone.utc)
    result = await session.execute(
        update(RewardGrant)
        .where(
            RewardGrant.source_order_id.in_([int(i) for i in order_ids]),
            RewardGrant.status.in_((str(GrantStatus.PENDING), str(GrantStatus.AVAILABLE))),
        )
        .values(status=str(GrantStatus.CANCELLED), resolved_at=now, review_note=reason[:255])
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return int(result.rowcount or 0)


async def cancel_after_void(session: AsyncSession, *, order_id: int, reason: str) -> bool:
    """Best effort after a committed payment void; logged, never raised. False when it failed."""
    try:
        await cancel_order_grants(session, [int(order_id)], reason=reason)
    except Exception:  # noqa: BLE001 - the void already committed; a failed cancellation is logged
        logger.warning("reward grant cancellation failed order=%s", order_id, exc_info=True)
        await rollback_quiet(session)
        return False
    return True


async def cancel_after_cancellation(session: AsyncSession, *, service_id: int, reason: str) -> bool:
    """Best effort after a committed service cancellation: the grants of its current period's orders.

    False when it failed."""
    try:
        service = await session.get(UserService, int(service_id))
        if service is not None:
            await cancel_order_grants(session, await period_order_ids(session, service), reason=reason)
    except Exception:  # noqa: BLE001 - the cancellation already committed; a failed cancellation is logged
        logger.warning("reward grant cancellation failed service=%s", service_id, exc_info=True)
        await rollback_quiet(session)
        return False
    return True


async def list_customer_grants(session: AsyncSession, *, user_id: int, shop_id: int | None) -> list[RewardGrant]:
    """The customer's open grants in this shop, usable ones first."""
    rows = await session.scalars(
        select(RewardGrant)
        .where(RewardGrant.user_id == int(user_id), shop_clause(shop_id), RewardGrant.status.in_(OPEN_STATUSES))
        .order_by(RewardGrant.expires_at, RewardGrant.id)
        .limit(CUSTOMER_LIST_LIMIT)
    )
    order = {status: rank for rank, status in enumerate(
        (GrantStatus.AVAILABLE, GrantStatus.APPLYING, GrantStatus.REVIEW, GrantStatus.PENDING))}
    return sorted(rows.all(), key=lambda grant: order.get(grant.status, len(order)))


async def customer_grant(
    session: AsyncSession, *, user_id: int, shop_id: int | None, grant_id: int
) -> RewardGrant:
    """One of the customer's own grants in this shop; raises ``ValueError`` for anyone else's."""
    grant = await session.scalar(
        select(RewardGrant).where(
            RewardGrant.id == int(grant_id), RewardGrant.user_id == int(user_id), shop_clause(shop_id),
        ).execution_options(populate_existing=True)  # status moves by bulk updates; never trust a cached row
    )
    if grant is None:
        raise ValueError("هدیه پیدا نشد")
    return grant
