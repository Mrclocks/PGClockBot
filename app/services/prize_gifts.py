"""Volume and days prizes of the club (points rewards and the lucky wheel) as gifts.

A prize is paid for in the same transaction that issues its gift (points debited, spin recorded), so
the customer never pays without getting it and the gift is never issued twice (unique key). No
panel call runs inside that transaction. Putting the gift on a service happens after the commit
through ``reward_grant_apply``: an atomic claim, the shop's PAYG charge, and staff review when the
panel outcome is unknown. A gift that cannot go on the chosen service stays in «هدیه‌های من».
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RewardGrant
from app.py_compat import StrEnum
from app.services.redact import user_safe_error
from app.services.referral_gift_settings import KIND_DURATION, KIND_VOLUME
from app.services.reward_grant_apply import GiftInReview, apply_grant
from app.services.reward_grants import GrantRequest, issue_grant

PRIZE_KINDS: dict[str, str] = {"traffic_gb": KIND_VOLUME, "time_days": KIND_DURATION}
# How long an unused prize gift stays in «هدیه‌های من».
PRIZE_GIFT_DAYS = 30
KEPT_MESSAGE = "روی این سرویس اعمال نشد: {reason}\nهدیه در «هدیه‌های من» مانده است و می‌توانید آن را روی سرویس دیگری بگذارید."


class PrizeOutcome(StrEnum):
    APPLIED = "applied"
    REVIEW = "review"
    KEPT = "kept"


@dataclass(frozen=True, slots=True)
class PrizeApplyResult:
    outcome: PrizeOutcome
    message: str


def is_prize_gift(prize_type: str) -> bool:
    return prize_type in PRIZE_KINDS


async def issue_prize_gift(
    session: AsyncSession, *, shop_id: int | None, user_id: int, source: str, key: str, prize_type: str,
    amount: int, now: datetime | None = None,
) -> RewardGrant:
    """Add the prize's gift in the caller's transaction (the caller commits); the same key gives the same gift."""
    if not is_prize_gift(prize_type) or int(amount) <= 0:
        raise ValueError("مقدار جایزه نامعتبر است")
    now = now or datetime.now(timezone.utc)
    issue_key = f"{source}:{key}"[:96]
    grant = await issue_grant(session, GrantRequest(
        shop_id=shop_id, user_id=int(user_id), source=source, issue_key=issue_key,
        kind=PRIZE_KINDS[prize_type], amount=int(amount), available_at=now,
        expires_at=now + timedelta(days=PRIZE_GIFT_DAYS), available_now=True,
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
