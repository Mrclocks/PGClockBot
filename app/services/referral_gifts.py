"""Invite gift: volume or days for the inviter and the invited friend after the friend's first purchase.

Runs right after a delivery commits and only writes ``reward_grants`` rows, so it never slows the
delivery with a panel call and is safe to run twice (one grant per side and friend, by key). The
gift waits for the shop's hold, never shorter than its cancellation window, so a purchase that is
voided or cancelled in that time takes the gift with it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Plan, RewardGrant
from app.services.db_safe import rollback_and_reload
from app.services.referral_gift_settings import ReferralGiftSettings, load_settings
from app.services.referral_rewards import RENEWAL_NOTE_PREFIXES, RESELLER_NOTE_PREFIXES
from app.services.referral_scope import is_referral_of_shop
from app.services.reward_grants import (
    SOURCE_INVITEE,
    SOURCE_INVITER,
    GrantRequest,
    GrantStatus,
    issue_grant,
    shop_clause,
)
from app.services.service_cancellation_settings import CANCEL_BOUNDS, ENABLED_KEY, WINDOW_DAYS_KEY
from app.services.users import get_setting

logger = logging.getLogger(__name__)


def _month_start(at: datetime) -> datetime:
    return at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _order_shop(order: Order) -> int | None:
    return int(order.reseller_id) if order.reseller_id else None


async def hold_hours(session: AsyncSession, shop_id: int | None, settings: ReferralGiftSettings) -> int:
    """The shop's wait before a gift is usable, never shorter than its cancellation window."""
    hours = settings.hold_hours
    enabled = str(await get_setting(session, ENABLED_KEY, "1", reseller_id=shop_id or 0) or "1")
    if enabled.strip().lower() in {"1", "true", "on", "yes"}:
        raw = str(await get_setting(session, WINDOW_DAYS_KEY, "0", reseller_id=shop_id or 0) or "0")
        low, high = CANCEL_BOUNDS[WINDOW_DAYS_KEY]
        try:
            window_days = min(max(int(raw.strip()), low), high)
        except ValueError:
            window_days = 0
        hours = max(hours, window_days * 24)
    return hours


async def _gift_buyer(
    session: AsyncSession, order: Order, settings: ReferralGiftSettings
) -> BotUser | None:
    """The invited buyer when ``order`` is their first paid purchase in the inviting shop."""
    shop_id = _order_shop(order)
    note = (order.note or "").strip()
    if order.status != OrderStatus.DELIVERED.value or note.startswith(RESELLER_NOTE_PREFIXES + RENEWAL_NOTE_PREFIXES):
        return None
    if int(order.amount or 0) <= 0 or int(order.amount) < settings.min_order_amount:
        return None
    buyer = await session.get(BotUser, int(order.user_id))
    if buyer is None or not is_referral_of_shop(buyer, shop_id) or int(buyer.referred_by_id) == int(buyer.id):
        return None
    if order.plan_id:
        plan = await session.get(Plan, int(order.plan_id))
        if plan is not None and bool(plan.is_trial):
            return None
    shop_orders = Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == shop_id
    earlier = await session.scalar(
        select(Order.id).where(
            Order.user_id == int(buyer.id), shop_orders, Order.id < int(order.id),
            Order.status == OrderStatus.DELIVERED.value, Order.amount > 0,
        ).limit(1)
    )
    return None if earlier is not None else buyer


async def _inviter_under_cap(
    session: AsyncSession, referrer_id: int, shop_id: int | None, settings: ReferralGiftSettings, now: datetime
) -> bool:
    """Whether the inviter may get another gift this month; locks the inviter so the count holds."""
    if settings.monthly_cap <= 0:
        return True
    await session.execute(select(BotUser.id).where(BotUser.id == int(referrer_id)).with_for_update())
    used = await session.scalar(
        select(func.count(RewardGrant.id)).where(
            RewardGrant.user_id == int(referrer_id), shop_clause(shop_id),
            RewardGrant.source == SOURCE_INVITER, RewardGrant.created_at >= _month_start(now),
            RewardGrant.status != str(GrantStatus.CANCELLED),
        )
    )
    return int(used or 0) < settings.monthly_cap


async def gift_for_order(session: AsyncSession, order: Order, *, now: datetime | None = None) -> list[RewardGrant]:
    """Issue this order's invite gifts once and commit; empty when it earns none."""
    now = now or datetime.now(timezone.utc)
    shop_id = _order_shop(order)
    settings = await load_settings(session, shop_id)
    if not settings.gives_anything:
        return []
    buyer = await _gift_buyer(session, order, settings)
    if buyer is None:
        return []
    available_at = now + timedelta(hours=await hold_hours(session, shop_id, settings))
    expires_at = available_at + timedelta(days=settings.expire_days)
    buyer_id, referrer_id = int(buyer.id), int(buyer.referred_by_id)
    shop_key = int(shop_id or 0)

    def request(side: str, user_id: int, other_id: int, kind: str, amount: int) -> GrantRequest:
        return GrantRequest(
            shop_id=shop_id, user_id=user_id, source=side, issue_key=f"ref-gift:{side}:{shop_key}:{buyer_id}",
            kind=kind, amount=amount, available_at=available_at, expires_at=expires_at,
            source_order_id=int(order.id), source_user_id=other_id,
        )

    issued: list[RewardGrant] = []
    if settings.invitee.amount > 0:
        grant = await issue_grant(session, request(
            SOURCE_INVITEE, buyer_id, referrer_id, settings.invitee.kind, settings.invitee.amount))
        issued += [grant] if grant else []
    if settings.inviter.amount > 0 and await _inviter_under_cap(session, referrer_id, shop_id, settings, now):
        grant = await issue_grant(session, request(
            SOURCE_INVITER, referrer_id, buyer_id, settings.inviter.kind, settings.inviter.amount))
        issued += [grant] if grant else []
    await session.commit()
    return issued


async def gift_after_delivery(session: AsyncSession, order: Order) -> None:
    """Best effort after a committed delivery: a gift failure never undoes the sale."""
    order_id = int(order.id)
    try:
        await gift_for_order(session, order)
    except Exception:  # noqa: BLE001 - optional reward after a committed delivery; logged and rolled back
        logger.warning("referral gift failed order=%s", order_id, exc_info=True)
        await rollback_and_reload(session, order)  # the caller still reads the delivered order
