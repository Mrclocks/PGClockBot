"""How many trials one customer may take in a shop, and how long they wait between two of them.

The claim row counts the trials a customer took and keeps when the last one was taken. ``None`` there
means nothing is left to wait for: the last trial was not delivered, or staff lifted the wait.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import ScalarSelect

from app.db.models import BotUser, Order, Plan, TrialClaim, UserService
from app.services.jalali_date import format_jalali
from app.services.numbers import to_fa_digits
from app.services.service_scope import shop_services_clause
from app.services.trial_limits import (
    DEFAULT_INTERVAL_DAYS,
    DEFAULT_LIMIT,
    INTERVAL_BOUNDS,
    INTERVAL_KEY,
    LIMIT_BOUNDS,
    LIMIT_KEY,
    bounded_number,
)
from app.services.trial_state import (
    UNFINISHED_STATUSES,
    has_running_trial_clause,
    has_unfinished_trial_clause,
    is_buyer_clause,
)
from app.services.users import on

# On: a customer who already owns a service in the shop, or bought from it, may still take a trial.
TRIAL_SERVICE_OWNERS_KEY = "trial_for_service_owners"

ALREADY_TAKEN = "پلن تست رایگان را قبلاً دریافت کرده‌اید"
STILL_RUNNING = "تست قبلی شما هنوز فعال است؛ بعد از پایان آن دوباره تلاش کنید"
BEING_DELIVERED = "تست قبلی شما هنوز در حال آماده‌سازی است"


@dataclass(frozen=True, slots=True)
class TrialRules:
    limit: int
    interval: timedelta
    is_open_to_customers: bool


def trial_rules(settings: Mapping[str, str] | None) -> TrialRules:
    """The shop's rules; a missing or unreadable value is the default (one trial, 30 days)."""
    values = settings or {}
    return TrialRules(
        limit=bounded_number(values.get(LIMIT_KEY), LIMIT_BOUNDS, DEFAULT_LIMIT),
        interval=timedelta(days=bounded_number(values.get(INTERVAL_KEY), INTERVAL_BOUNDS, DEFAULT_INTERVAL_DAYS)),
        is_open_to_customers=on(values.get(TRIAL_SERVICE_OWNERS_KEY)),
    )


def trial_shop_key(shop_id: int | None) -> str:
    """The ``TrialClaim.shop_key`` of a shop (``None`` = the platform)."""
    return "platform" if shop_id is None else str(int(shop_id))


def shop_customer_clause(shop_id: int | None, user_column) -> ColumnElement[bool]:
    """Owns a service of this shop other than a trial, or bought from it once."""
    trial_plan = exists(select(Plan.id).where(Plan.id == UserService.plan_id, Plan.is_trial.is_(True)))
    owns_service = exists(
        select(UserService.id).where(
            UserService.bot_user_id == user_column, shop_services_clause(shop_id), ~trial_plan
        )
    )
    return or_(owns_service, is_buyer_clause(shop_id, user_column))


async def is_shop_customer(session: AsyncSession, user_id: int, shop_id: int | None) -> bool:
    return bool(
        await session.scalar(
            select(BotUser.id).where(BotUser.id == int(user_id), shop_customer_clause(shop_id, BotUser.id))
        )
    )


def quota_left_clause(rules: TrialRules, now: datetime, claim: type[TrialClaim] = TrialClaim) -> ColumnElement[bool]:
    """The claim allows another trial now: one is left and the wait is over."""
    return and_(
        claim.used_count < rules.limit,
        or_(claim.last_claimed_at.is_(None), claim.last_claimed_at <= now - rules.interval),
    )


def resettable_clause(shop_id: int | None, user_column, rules: TrialRules, now: datetime) -> ColumnElement[bool]:
    """A reset would let this customer take a trial now, and without it they could not.

    ``BotUser`` must be part of the query. Someone the shop's rules refuse anyway (its customers, while
    the trial is closed to them) is left out: the reset would change nothing they can see.
    """
    claim = aliased(TrialClaim)
    waits = exists(
        select(claim.id).where(
            claim.user_id == user_column, claim.shop_key == trial_shop_key(shop_id),
            ~quota_left_clause(rules, now, claim),
        )
    )
    clauses = [
        waits,
        BotUser.is_blocked.is_(False),
        ~has_running_trial_clause(shop_id, user_column, now),
        ~has_unfinished_trial_clause(shop_id, user_column),
    ]
    if not rules.is_open_to_customers:
        clauses.append(~shop_customer_clause(shop_id, user_column))
    return and_(*clauses)


async def reopen_trials(session: AsyncSession, claim_ids: ScalarSelect, rules: TrialRules, now: datetime) -> int:
    """Lift the wait of these claims and, where every trial was used, give one back; nothing is committed.

    The count is set, not lowered, so running it twice gives one trial, never two.
    """
    result = await session.execute(
        update(TrialClaim)
        # Checked on the row itself too: a reset that ran beside this one has already reopened it.
        .where(TrialClaim.id.in_(claim_ids), ~quota_left_clause(rules, now))
        .values(used_count=func.least(TrialClaim.used_count, rules.limit - 1), last_claimed_at=None)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


@dataclass(frozen=True, slots=True)
class TrialAllowance:
    """Where one customer stands in one shop."""

    used: int
    limit: int
    next_at: datetime | None  # when the wait ends; None when there is nothing to wait for
    is_running: bool
    is_being_delivered: bool

    @property
    def refusal(self) -> str | None:
        """Why no trial can be taken now, in the customer's words; None when one can."""
        if self.used >= self.limit:
            if self.limit == 1:
                return ALREADY_TAKEN
            return f"سهمیهٔ تست شما تمام شده است ({to_fa_digits(self.used)} از {to_fa_digits(self.limit)})"
        if self.is_being_delivered:
            return BEING_DELIVERED
        if self.is_running:
            return STILL_RUNNING
        if self.next_at is not None:
            return f"تست بعدی شما از {format_jalali(self.next_at, with_time=True)} فعال می‌شود"
        return None


async def trial_allowance(
    session: AsyncSession, *, user_id: int, shop_id: int | None, settings: Mapping[str, str] | None,
    now: datetime | None = None,
) -> TrialAllowance:
    now = now or datetime.now(timezone.utc)
    rules = trial_rules(settings)
    row = (
        await session.execute(
            select(TrialClaim.used_count, TrialClaim.last_claimed_at, Order.status)
            .outerjoin(Order, Order.id == TrialClaim.order_id)
            .where(TrialClaim.user_id == int(user_id), TrialClaim.shop_key == trial_shop_key(shop_id))
        )
    ).first()
    used, last_at, order_status = row if row is not None else (0, None, None)
    next_at = last_at + rules.interval if last_at is not None else None
    # The running trial is only worth a query when the quota alone does not refuse already.
    is_running = used < rules.limit and bool(
        await session.scalar(
            select(BotUser.id).where(
                BotUser.id == int(user_id), has_running_trial_clause(shop_id, BotUser.id, now)
            )
        )
    )
    return TrialAllowance(
        used=int(used),
        limit=rules.limit,
        next_at=next_at if next_at is not None and next_at > now else None,
        is_running=is_running,
        is_being_delivered=order_status in UNFINISHED_STATUSES,
    )
