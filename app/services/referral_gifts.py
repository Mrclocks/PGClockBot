"""Invite gift: volume, days or a new service for the inviter and the invited friend after the friend's first purchase,
or when the friend joins if the shop gives it without a purchase.

Runs right after a delivery commits and only writes ``reward_grants`` rows, so it never slows the
delivery with a panel call and is safe to run twice (one grant per side and friend, by key). The
gift waits for the shop's hold, never shorter than its cancellation window, so a purchase that is
voided or cancelled in that time takes the gift with it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Plan, RewardGrant
from app.services.db_safe import rollback_and_reload
from app.services.moved_purchases import is_unpriced_purchase
from app.services.referral_gift_settings import GiftSide, ReferralGiftSettings, load_settings
from app.services.referral_rewards import RENEWAL_NOTE_PREFIXES, RESELLER_NOTE_PREFIXES
from app.services.referral_scope import is_referral_of_shop
from app.services.reward_grants import (
    SOURCE_INVITEE,
    SOURCE_INVITER,
    GrantRequest,
    GrantStatus,
    gift_terms,
    hold_with_cancel_window,
    issue_grant,
    shop_clause,
)

logger = logging.getLogger(__name__)


def _month_start(at: datetime) -> datetime:
    return at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _order_shop(order: Order) -> int | None:
    return int(order.reseller_id) if order.reseller_id else None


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
            Order.status == OrderStatus.DELIVERED.value, or_(Order.amount > 0, is_unpriced_purchase()),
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


@dataclass(frozen=True, slots=True)
class _GiftEvent:
    """Who an invite gift is for, when it becomes usable, and the purchase that earned it, if any."""

    shop_id: int | None
    buyer_id: int
    referrer_id: int
    available_at: datetime
    expires_at: datetime
    source_order_id: int | None = None


async def _issue_sides(
    session: AsyncSession, event: _GiftEvent, settings: ReferralGiftSettings, now: datetime
) -> list[RewardGrant]:
    """Add each side's grant once; the keys do not name the event, so signup and purchase never both give."""
    shop_key = int(event.shop_id or 0)

    async def issue(side: str, user_id: int, other_id: int, gift: GiftSide) -> RewardGrant | None:
        terms = await gift_terms(session, event.shop_id, gift.kind, gift.amount)
        if terms is None:
            return None
        return await issue_grant(session, GrantRequest(
            shop_id=event.shop_id, user_id=user_id, source=side,
            issue_key=f"ref-gift:{side}:{shop_key}:{event.buyer_id}", kind=terms.kind, amount=terms.amount,
            available_at=event.available_at, expires_at=event.expires_at, source_order_id=event.source_order_id,
            source_user_id=other_id, plan_id=terms.plan_id, plan_name=terms.plan_name,
        ))

    issued: list[RewardGrant] = []
    if settings.invitee.amount > 0:
        grant = await issue(SOURCE_INVITEE, event.buyer_id, event.referrer_id, settings.invitee)
        issued += [grant] if grant else []
    if settings.inviter.amount > 0 and await _inviter_under_cap(
        session, event.referrer_id, event.shop_id, settings, now
    ):
        grant = await issue(SOURCE_INVITER, event.referrer_id, event.buyer_id, settings.inviter)
        issued += [grant] if grant else []
    return issued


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
    available_at = now + timedelta(hours=await hold_with_cancel_window(session, shop_id, settings.hold_hours))
    event = _GiftEvent(
        shop_id=shop_id, buyer_id=int(buyer.id), referrer_id=int(buyer.referred_by_id),
        available_at=available_at, expires_at=available_at + timedelta(days=settings.expire_days),
        source_order_id=int(order.id),
    )
    issued = await _issue_sides(session, event, settings, now)
    await session.commit()
    return issued


async def gift_for_signup(session: AsyncSession, friend: BotUser, *, now: datetime | None = None) -> list[RewardGrant]:
    """Issue the invite gifts when ``friend`` joins, if their shop gives them without a purchase; commits.

    There is no purchase to cancel, so the gifts wait only for the shop's hold.
    """
    shop_id = int(friend.referral_shop_id) if friend.referral_shop_id else None
    if not is_referral_of_shop(friend, shop_id) or int(friend.referred_by_id) == int(friend.id):
        return []
    settings = await load_settings(session, shop_id)
    if not (settings.gives_anything and settings.on_signup):
        return []
    now = now or datetime.now(timezone.utc)
    available_at = now + timedelta(hours=settings.hold_hours)
    event = _GiftEvent(
        shop_id=shop_id, buyer_id=int(friend.id), referrer_id=int(friend.referred_by_id),
        available_at=available_at, expires_at=available_at + timedelta(days=settings.expire_days),
    )
    issued = await _issue_sides(session, event, settings, now)
    await session.commit()
    return issued


async def gift_after_signup(session: AsyncSession, friend: BotUser) -> None:
    """Best effort after a committed registration: a gift failure never blocks joining."""
    friend_id = int(friend.id)
    try:
        await gift_for_signup(session, friend)
    except Exception:  # noqa: BLE001 - optional reward after a committed registration; logged and rolled back
        logger.warning("referral signup gift failed user=%s", friend_id, exc_info=True)
        await rollback_and_reload(session, friend)  # the caller still reads the registered user


async def gift_after_delivery(session: AsyncSession, order: Order) -> bool:
    """Best effort after a committed delivery: a gift failure never undoes the sale. False when it failed."""
    order_id = int(order.id)
    try:
        await gift_for_order(session, order)
    except Exception:  # noqa: BLE001 - optional reward after a committed delivery; logged and rolled back
        logger.warning("referral gift failed order=%s", order_id, exc_info=True)
        await rollback_and_reload(session, order)  # the caller still reads the delivered order
        return False
    return True
