"""Staff view of a shop's gifts, and the decision on a gift whose panel outcome is unknown.

Every read and write is scoped by the shop the caller resolved from the signed-in staff. A gift
needs a decision when it is in ``review``, or has been ``applying`` longer than any panel call can
take (the process stopped mid-way). Staff check the service on the panel and record what happened:
«اعمال شد» seals it; «اعمال نشد» gives it back to the customer to use again. A service gift is
never decided here: staff settle its order under failed deliveries and the gift follows it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, RewardGrant, UserService
from app.services.referral_gift_settings import KIND_SERVICE
from app.services.reward_grants import GrantStatus, shop_clause
from app.services.staff_audit import StaffActor, add_staff_action

PAGE_LIMIT = 50
# Longer than any panel call with its retries; an «applying» gift past this was interrupted.
STUCK_APPLYING_AFTER = timedelta(minutes=15)
# A gift given back after review gets at least this long to be used, even if its deadline passed.
RETURN_GRACE = timedelta(days=3)
OUTCOME_APPLIED = "applied"
OUTCOME_RETURNED = "returned"
FILTERS: tuple[str, ...] = ("review", "available", "pending", "applied", "closed")


@dataclass(frozen=True, slots=True)
class GrantRow:
    grant: RewardGrant
    customer: str
    service: str | None
    needs_decision: bool


def needs_decision_clause(now: datetime) -> ColumnElement[bool]:
    return or_(
        RewardGrant.status == str(GrantStatus.REVIEW),
        and_(RewardGrant.status == str(GrantStatus.APPLYING),
             RewardGrant.apply_started_at < now - STUCK_APPLYING_AFTER),
    )


def _filter_clause(name: str, now: datetime) -> ColumnElement[bool]:
    if name == "review":
        return needs_decision_clause(now)
    if name == "closed":
        return RewardGrant.status.in_((str(GrantStatus.EXPIRED), str(GrantStatus.CANCELLED)))
    return RewardGrant.status == name


def _customer_label(user: BotUser) -> str:
    if user.username:
        return f"@{user.username}"
    return (user.full_name or "").strip() or f"#{int(user.id)}"


async def list_grants(
    session: AsyncSession, shop_id: int | None, *, filter_name: str, now: datetime | None = None,
) -> list[GrantRow]:
    """The shop's newest gifts under one filter, with who owns them and where they went."""
    now = now or datetime.now(timezone.utc)
    name = filter_name if filter_name in FILTERS else FILTERS[0]
    result = await session.execute(
        select(RewardGrant, BotUser, UserService.pg_username, UserService.display_name)
        .join(BotUser, BotUser.id == RewardGrant.user_id)
        .outerjoin(UserService, UserService.id == RewardGrant.target_service_id)
        .where(shop_clause(shop_id), _filter_clause(name, now))
        .order_by(RewardGrant.id.desc())
        .limit(PAGE_LIMIT)
    )
    rows: list[GrantRow] = []
    for grant, user, pg_username, display_name in result.all():
        service = (display_name or "").strip() or pg_username
        stuck = grant.status == GrantStatus.REVIEW or (
            grant.status == GrantStatus.APPLYING and grant.apply_started_at is not None
            and grant.apply_started_at < now - STUCK_APPLYING_AFTER
        )
        rows.append(GrantRow(grant=grant, customer=_customer_label(user), service=service, needs_decision=stuck))
    return rows


async def grant_counts(session: AsyncSession, shop_id: int | None, *, now: datetime | None = None) -> dict[str, int]:
    """How many of the shop's gifts are under each filter."""
    now = now or datetime.now(timezone.utc)
    by_status = dict((await session.execute(
        select(RewardGrant.status, func.count(RewardGrant.id))
        .where(shop_clause(shop_id)).group_by(RewardGrant.status)
    )).all())
    review = int(await session.scalar(
        select(func.count(RewardGrant.id)).where(shop_clause(shop_id), needs_decision_clause(now))
    ) or 0)
    return {
        "review": review,
        "available": int(by_status.get(GrantStatus.AVAILABLE, 0)),
        "pending": int(by_status.get(GrantStatus.PENDING, 0)),
        "applied": int(by_status.get(GrantStatus.APPLIED, 0)),
        "closed": int(by_status.get(GrantStatus.EXPIRED, 0)) + int(by_status.get(GrantStatus.CANCELLED, 0)),
    }


async def resolve_grant(
    session: AsyncSession, shop_id: int | None, grant_id: int, *, outcome: str, actor: StaffActor,
    now: datetime | None = None,
) -> None:
    """Record what the panel shows for a gift that needs a decision; raises ``ValueError``.

    Atomic: two staff deciding at once, or a decision on a gift that moved on, change nothing.
    """
    now = now or datetime.now(timezone.utc)
    if outcome == OUTCOME_APPLIED:
        values: dict[str, object] = {"status": str(GrantStatus.APPLIED), "resolved_at": now}
        action = "gift_mark_applied"
    elif outcome == OUTCOME_RETURNED:
        values = {
            "status": str(GrantStatus.AVAILABLE), "target_service_id": None, "apply_started_at": None,
            "review_note": None, "expires_at": func.greatest(RewardGrant.expires_at, now + RETURN_GRACE),
        }
        action = "gift_return"
    else:
        raise ValueError("تصمیم نامعتبر است")
    result = await session.execute(
        update(RewardGrant)
        .where(RewardGrant.id == int(grant_id), shop_clause(shop_id), needs_decision_clause(now),
               RewardGrant.kind != KIND_SERVICE)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError("این هدیه نیازی به تصمیم ندارد، تصمیم آن قبلاً ثبت شده یا سرویس هدیه است"
                         " (وضعیت سرویس هدیه از سفارشش در «تحویل‌های ناموفق» خوانده می‌شود)")
    add_staff_action(session, actor, action=action, target_type="reward_grant", target_id=int(grant_id))
    await session.commit()
