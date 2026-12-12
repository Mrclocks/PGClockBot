"""Volume, days and service prizes of the club (points rewards and the lucky wheel) as gifts.

A prize is paid for in the same transaction that issues its gift (points debited, spin recorded), so
the customer never pays without getting it and the gift is never issued twice (unique key). No
panel call runs inside that transaction. Putting the gift on a service happens after the commit
through ``reward_grant_apply``: an atomic claim, the shop's PAYG charge, and staff review when the
panel outcome is unknown. A gift that cannot go on the chosen service stays in «هدیه‌های من».
A service prize stays there too until the customer receives it (``service_gift_delivery``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RewardGrant
from app.py_compat import StrEnum
from app.services.gift_plans import gift_plan
from app.services.numbers import to_fa_digits
from app.services.redact import user_safe_error
from app.services.referral_gift_settings import KIND_DURATION, KIND_SERVICE, KIND_VOLUME
from app.services.reward_grant_apply import GiftInReview, apply_grant
from app.services.reward_grants import GrantRequest, issue_grant

# A service prize stores its plan id as its value.
PRIZE_SERVICE = "service_plan"
PRIZE_SERVICE_LABEL = "سرویس هدیه"
PRIZE_KINDS: dict[str, str] = {"traffic_gb": KIND_VOLUME, "time_days": KIND_DURATION, PRIZE_SERVICE: KIND_SERVICE}
SAVED_MESSAGE = "سرویس هدیه به «هدیه‌های من» اضافه شد؛ از آنجا آن را دریافت کنید."
# How long an unused prize gift stays in «هدیه‌های من».
PRIZE_GIFT_DAYS = 30
KEPT_MESSAGE = "روی این سرویس اعمال نشد: {reason}\nهدیه در «هدیه‌های من» مانده است و می‌توانید آن را روی سرویس دیگری بگذارید."


class PrizeOutcome(StrEnum):
    APPLIED = "applied"
    REVIEW = "review"
    KEPT = "kept"
    # A service prize: nothing to apply yet, the customer receives it from «هدیه‌های من».
    SAVED = "saved"


@dataclass(frozen=True, slots=True)
class PrizeApplyResult:
    outcome: PrizeOutcome
    message: str


def is_prize_gift(prize_type: str) -> bool:
    return prize_type in PRIZE_KINDS


async def staff_prize_value(
    session: AsyncSession, *, shop_id: int | None, prize_type: str, value: int, plan_field: str | None = None,
) -> int:
    """The value staff saved for a prize: for a service prize, the plan chosen in ``plan_field``
    (or already in ``value``), checked against the shop's catalog; raises ``ValueError``."""
    if prize_type != PRIZE_SERVICE:
        return value
    raw = (plan_field or "").strip()
    plan_id = int(raw) if raw.isdigit() and len(raw) <= 10 else int(value or 0)
    return await checked_prize_value(session, shop_id=shop_id, prize_type=prize_type, value=plan_id)


def prize_value_text(prize_type: str, value: int) -> str | None:
    """The amount to show next to a prize's type; None when it has none to show (a service
    prize's value is its plan id, and its name or label already says which service)."""
    if prize_type in {"none", PRIZE_SERVICE}:
        return None
    return to_fa_digits(int(value or 0))


def typed_prize_value(type_label: str, prize_type: str, value: int) -> str:
    """«نوع: مقدار», or the type alone when the prize has no amount to show."""
    shown = prize_value_text(prize_type, value)
    return type_label if shown is None else f"{type_label}: {shown}"


def needs_target_service(prize_type: str) -> bool:
    """Volume and days go on a service the customer picks; a service prize makes its own."""
    return is_prize_gift(prize_type) and prize_type != PRIZE_SERVICE


async def checked_prize_value(session: AsyncSession, *, shop_id: int | None, prize_type: str, value: int) -> int:
    """The value to store for a prize: a service prize's plan must be one the shop can give now."""
    if prize_type != PRIZE_SERVICE:
        return value
    return (await gift_plan(session, shop_id, value)).plan_id


async def issue_prize_gift(
    session: AsyncSession, *, shop_id: int | None, user_id: int, source: str, key: str, prize_type: str,
    amount: int, now: datetime | None = None,
) -> RewardGrant:
    """Add the prize's gift in the caller's transaction (the caller commits); the same key gives the same gift."""
    if not is_prize_gift(prize_type) or int(amount) <= 0:
        raise ValueError("مقدار جایزه نامعتبر است")
    now = now or datetime.now(timezone.utc)
    issue_key = f"{source}:{key}"[:96]
    plan_id, plan_name, amount = None, None, int(amount)
    if prize_type == PRIZE_SERVICE:
        plan = await gift_plan(session, shop_id, amount)
        plan_id, plan_name, amount = plan.plan_id, plan.name, 1
    grant = await issue_grant(session, GrantRequest(
        shop_id=shop_id, user_id=int(user_id), source=source, issue_key=issue_key,
        kind=PRIZE_KINDS[prize_type], amount=amount, available_at=now,
        expires_at=now + timedelta(days=PRIZE_GIFT_DAYS), available_now=True, plan_id=plan_id, plan_name=plan_name,
    ))
    if grant is not None:
        return grant
    existing = await session.scalar(select(RewardGrant).where(RewardGrant.issue_key == issue_key))
    if existing is None:
        raise ValueError("ثبت جایزه انجام نشد؛ دوباره تلاش کنید")
    return existing


async def apply_prize_gift(
    session: AsyncSession, *, user_id: int, shop_id: int | None, grant_id: int, service_id: int,
) -> PrizeApplyResult:
    """Put a committed prize gift on the customer's chosen service; never raises for a refusal."""
    try:
        await apply_grant(session, user_id=user_id, shop_id=shop_id, grant_id=grant_id, service_id=service_id)
    except GiftInReview as exc:
        return PrizeApplyResult(PrizeOutcome.REVIEW, str(exc))
    except ValueError as exc:
        return PrizeApplyResult(PrizeOutcome.KEPT, KEPT_MESSAGE.format(reason=user_safe_error(exc, limit=150)))
    return PrizeApplyResult(PrizeOutcome.APPLIED, "جایزه روی سرویس اعمال شد")


def stored_gift_result(meta_json: str | None) -> PrizeApplyResult | None:
    """How putting a redeemed gift on its service went, as the redemption recorded it."""
    try:
        meta = json.loads(meta_json or "{}")
    except ValueError:
        return None
    raw = meta.get("gift_outcome") if isinstance(meta, dict) else None
    if raw not in {o.value for o in PrizeOutcome}:
        return None
    return PrizeApplyResult(PrizeOutcome(raw), str(meta.get("gift_message") or ""))
