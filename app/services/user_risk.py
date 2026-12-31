"""Risk flags on a customer (new account, rejected receipts) and their labels."""

from __future__ import annotations

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Plan,
    ResellerSetting,
    Setting,
    Ticket,
)
from app.services.trial_limits import DEFAULT_LIMIT, LIMIT_KEY
from app.services.trial_quota import trial_rules


def parse_risk_flags(raw: str | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for part in str(raw).replace(";", ",").split(","):
        key = part.strip().lower()
        if key and key not in out:
            out.append(key)
    return out


def serialize_risk_flags(flags: list[str] | None) -> str | None:
    cleaned = parse_risk_flags(",".join(flags or []))
    return ",".join(cleaned) if cleaned else None


def compute_user_risk_flags(
    *,
    trial_count: int = 0,
    trial_limit: int = DEFAULT_LIMIT,
    rejected_payments: int = 0,
    open_tickets: int = 0,
    existing: list[str] | None = None,
) -> list[str]:
    flags = list(existing or [])
    if trial_count > trial_limit and "multi_trial" not in flags:
        flags.append("multi_trial")
    if rejected_payments >= 3 and "repeat_reject" not in flags:
        flags.append("repeat_reject")
    if open_tickets >= 3 and "many_tickets" not in flags:
        flags.append("many_tickets")
    return flags


async def _most_trials_in_a_shop(session: AsyncSession, user_id: int) -> tuple[int, int]:
    """(delivered trials, trials allowed) of the shop where this person is furthest over the limit."""
    rows = await session.execute(
        select(Order.reseller_id, func.count(), ResellerSetting.value)
        .join(Plan, Plan.id == Order.plan_id)
        .outerjoin(
            ResellerSetting,
            and_(ResellerSetting.reseller_user_id == Order.reseller_id, ResellerSetting.key == LIMIT_KEY),
        )
        .where(Order.user_id == user_id, Order.status == OrderStatus.DELIVERED.value, Plan.is_trial.is_(True))
        .group_by(Order.reseller_id, ResellerSetting.value)
    )
    platform_limit = await session.scalar(select(Setting.value).where(Setting.key == LIMIT_KEY))
    shops = [
        (int(count), trial_rules({LIMIT_KEY: platform_limit if shop_id is None else own}).limit)
        for shop_id, count, own in rows.all()
    ]
    return max(shops, key=lambda shop: shop[0] - shop[1], default=(0, DEFAULT_LIMIT))


async def refresh_user_risk(session: AsyncSession, user: BotUser) -> list[str]:
    trial_count, trial_limit = await _most_trials_in_a_shop(session, int(user.id))
    rejected = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Payment)
                .where(
                    Payment.user_id == user.id,
                    Payment.status == PaymentStatus.REJECTED.value,
                )
            )
        ).scalar()
        or 0
    )
    tickets = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Ticket)
                .where(Ticket.user_id == user.id, Ticket.status == "open")
            )
        ).scalar()
        or 0
    )
    existing = [f for f in parse_risk_flags(user.risk_flags) if f == "manual"]
    flags = compute_user_risk_flags(
        trial_count=trial_count,
        trial_limit=trial_limit,
        rejected_payments=rejected,
        open_tickets=tickets,
        existing=existing,
    )
    user.risk_flags = serialize_risk_flags(flags)
    await session.flush()
    return flags
