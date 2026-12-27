"""A representative moves to a smaller package when its current period ends.

Nothing is refunded and nothing changes until then. At the end of the period the new one is paid from the
wallet, at most for the prices the representative agreed to, through the same renewal as any other. While
it cannot start (an empty wallet, more sold than the package holds, a silent panel) the subscription ends
as usual and the start is tried again for a day.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PackageChange, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import is_payg
from app.services.db_safe import rollback_quiet
from app.services.package_changes import (
    CANCELLED,
    FAILED,
    SCHEDULE_GONE,
    SCHEDULED,
    WAY_NEXT_PERIOD,
    ScheduledTerms,
    move_state,
    new_change,
    open_change,
)
from app.services.pg_admin_subscription import (
    RENEW_MODE_FROM_CAPACITY,
    compute_renew_invoice,
    get_or_create_subscription,
)
from app.services.redact import user_safe_error
from app.services.reseller_package import (
    STALE_PAGE,
    _assert_target_allowed,
    _pg_username,
    may_start_next_period,
    renew_package,
)
from app.services.representative_plan_settings import NEXT_OFF, plan_rules
from app.services.reseller_shop_gates import assert_shop_allows_renew

logger = logging.getLogger(__name__)

NEXT_EXPLAIN = (
    "با «از دورهٔ بعد»، تا پایان همین دوره چیزی عوض نمی‌شود. همان موقع مبلغ از کیف پول کم و پلن جدید شروع می‌شود."
)
NOT_POSSIBLE = "این پلن را برای دورهٔ بعد نمی‌شود انتخاب کرد؛ صفحه را دوباره باز کنید"
PRICE_CHANGED = "مبلغ این پلن تغییر کرده است؛ صفحه را دوباره باز کنید"
NOT_STARTED = "شروع پلن جدید ناموفق بود"
RETRY_FOR = timedelta(days=1)
RETRY_EVERY = timedelta(hours=1)
DUE_LIMIT = 50
ERROR_LENGTH = 300


def _aware(value: datetime | None) -> datetime | None:
    # Stored timestamps are UTC; a naive value (from Python code or a test) is read as UTC.
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


def agreed_total(change: PackageChange, invoice: dict) -> int:
    """The most the representative agreed to: the prices it saw, for the extras it has now."""
    return (
        int(change.agreed_base) + int(invoice["extra_gb"]) * int(change.agreed_gb_price)
        + int(invoice["extra_users"]) * int(change.agreed_user_price)
    )


async def schedule_package(
    session: AsyncSession, *, profile: ResellerProfile, plan_id: int, generation: int, agreed_amount: int
) -> PackageChange:
    """Choose ``plan_id`` for the next period; a choice made before is replaced."""
    await assert_shop_allows_renew(session, profile)
    if is_payg(profile):
        raise ValueError(NOT_POSSIBLE)
    if not (await plan_rules(session)).may_choose_next:
        raise ValueError(NEXT_OFF)
    target = await session.get(ResellerPlan, int(plan_id))
    current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    sub = await get_or_create_subscription(session, _pg_username(profile))
    if int(sub.renew_generation or 0) != int(generation):
        raise ValueError(STALE_PAGE)
    if target is None or not may_start_next_period(current, target, sub, datetime.now(timezone.utc)):
        raise ValueError(NOT_POSSIBLE)
    await _assert_target_allowed(
        session, current=current, target=target, sub=sub, profile=profile, at_period_end=True
    )
    invoice = compute_renew_invoice(target, sub, moving=True)
    if int(invoice["total"]) > int(agreed_amount):
        raise ValueError(PRICE_CHANGED)
    change = await new_change(
        session, sub, from_plan_id=int(current.id), target=target, way=WAY_NEXT_PERIOD, amount=int(invoice["total"])
    )
    by_capacity = invoice["mode"] == RENEW_MODE_FROM_CAPACITY
    change.agreed_base = int(invoice["base"])
    change.agreed_gb_price = int(invoice["extra_gb_unit"]) if by_capacity else 0
    change.agreed_user_price = int(invoice["extra_user_unit"]) if by_capacity else 0
    change.status, change.period_started_at = SCHEDULED, sub.last_renewed_at
    if (waiting := await open_change(session, sub)) is not None:
        await move_state(session, waiting.id, expected=SCHEDULED, status=CANCELLED)
    session.add(change)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise ValueError(STALE_PAGE) from None
    return change


async def cancel_scheduled(session: AsyncSession, *, profile: ResellerProfile, change_id: int) -> None:
    """Take back the choice of this very shop; the current package simply stays."""
    change = await session.get(PackageChange, int(change_id))
    if change is None or change.shop_id is None or int(change.shop_id) != int(profile.user_id):
        raise ValueError(SCHEDULE_GONE)
    if not await move_state(session, change.id, expected=SCHEDULED, status=CANCELLED):
        raise ValueError(SCHEDULE_GONE)
    await session.commit()


async def _shop_of(session: AsyncSession, change: PackageChange, sub: PgAdminSubscription) -> ResellerProfile | None:
    """The shop, still in the period and package it chose from.

    None when a restored backup or a manual edit moved the subscription on without this choice.
    """
    if _aware(change.period_started_at) != _aware(sub.last_renewed_at) or None in (change.from_plan_id, change.to_plan_id):
        return None
    return await session.scalar(
        select(ResellerProfile).where(
            ResellerProfile.pg_admin_username == sub.pg_username, ResellerProfile.user_id == change.shop_id,
            ResellerProfile.plan_id == change.from_plan_id,
        ).limit(1)
    )


async def _start(
    session: AsyncSession, change: PackageChange, sub: PgAdminSubscription, profile: ResellerProfile
) -> dict:
    owner = await session.get(BotUser, int(profile.user_id))
    target = await session.get(ResellerPlan, int(change.to_plan_id))
    if owner is None or target is None:
        raise ValueError(NOT_POSSIBLE)
    terms = ScheduledTerms(int(change.id), agreed_total(change, compute_renew_invoice(target, sub, moving=True)))
    return await renew_package(
        session, owner=owner, profile=profile, plan_id=int(target.id), generation=int(sub.renew_generation or 0),
        scheduled=terms,
    )


async def _apply_one(session: AsyncSession, change_id: int, now: datetime) -> str | None:
    """Start one due period. Returns the state worth telling the shop about: started or not, once each."""
    change = await session.get(PackageChange, change_id, populate_existing=True)
    if change is None or change.status != SCHEDULED:
        return None
    sub = await session.get(PgAdminSubscription, int(change.subscription_id), populate_existing=True)
    profile = await _shop_of(session, change, sub) if sub is not None else None
    if profile is None:
        await move_state(session, change_id, expected=SCHEDULED, status=CANCELLED)
        await session.commit()
        return None
    ended, was_told = _aware(sub.expires_at), change.error is not None
    try:
        result = await _start(session, change, sub, profile)
    except ValueError as exc:
        reason = user_safe_error(exc, fallback=NOT_STARTED)[:ERROR_LENGTH]
    except Exception:
        # A start that was committed has closed the row already; any other failure charged nothing.
        logger.exception("next period not started change=%s", change_id)
        reason = NOT_STARTED
    else:
        for warning in result.get("warnings") or []:
            logger.warning("next period started with a warning change=%s: %s", change_id, warning)
        return "started"
    await rollback_quiet(session)
    status = FAILED if ended is not None and now - ended > RETRY_FOR else SCHEDULED
    kept = await move_state(session, change_id, expected=SCHEDULED, status=status, error=reason, tried_at=now)
    await session.commit()
    return "waiting" if kept and not was_told else None


async def apply_due_changes(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Start the chosen packages whose period has ended; one that fails does not stop the rest."""
    from app.services.subscription_notices import notify_next_package  # aiogram stack, only when due

    now = now or datetime.now(timezone.utc)
    due = list(await session.scalars(
        select(PackageChange.id)
        .join(PgAdminSubscription, PgAdminSubscription.id == PackageChange.subscription_id)
        .where(
            PackageChange.status == SCHEDULED, PgAdminSubscription.expires_at <= now,
            or_(PackageChange.tried_at.is_(None), PackageChange.tried_at <= now - RETRY_EVERY),
        )
        .order_by(PackageChange.tried_at.asc().nulls_first(), PackageChange.id)
        .limit(DUE_LIMIT)
    ))
    stats = {"started": 0, "waiting": 0}
    for change_id in due:
        try:
            outcome = await _apply_one(session, int(change_id), now)
            if outcome is None:
                continue
            stats[outcome] += 1
            await notify_next_package(session, int(change_id))
        except Exception:
            logger.warning("next period failed change=%s", change_id, exc_info=True)
            await rollback_quiet(session)
    return stats
