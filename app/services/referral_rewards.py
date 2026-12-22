"""Percentage referral reward: the referrer earns a share of each purchase by a customer they invited.

Extends the fixed one-time ``referral_bonus`` with a recurring share, inside the shop where the
invite was made (``BotUser.referral_shop_id``); the money only ever moves inside that shop's purse.

1. ``reward_after_delivery`` stores one ``pending`` reward per delivered order, with the percent of
   that moment, due after the shop's hold and never before its cancellation window has passed.
2. ``mature_rewards`` (a job) credits due rewards to the referrer's wallet, once each, after it
   checks again that the purchase still stands, so a failed cancellation step never pays out.
3. A void, or a cancellation of the service, inside the wait cancels the pending reward without
   moving money. A refund after the reward was credited takes it back as far as the wallet allows
   and records the rest as unrecoverable.
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Plan, ReferralReward, UserService
from app.py_compat import StrEnum
from app.services.cancellation_refund import period_order_ids
from app.services.db_safe import rollback_and_reload, rollback_quiet
from app.services.formatting import format_toman
from app.services.referral_reward_settings import (
    DAYS_KEY,
    HOLD_DAYS_KEY,
    PERCENT_KEY,
    REFERRAL_REWARD_BOUNDS,
    REFERRAL_REWARD_DEFAULTS,
    RENEWALS_KEY,
)
from app.services.referral_reward_recheck import check_due_rewards
from app.services.referral_scope import is_referral_of_shop
from app.services.service_cancellation_settings import CANCEL_BOUNDS, ENABLED_KEY, WINDOW_DAYS_KEY
from app.services.users import get_setting
from app.services.wallet import credit_wallet, debit_wallet, get_wallet_balance
from app.services.wallet_notices import send_wallet_notices

logger = logging.getLogger(__name__)

MATURE_BATCH = 500
# Orders that buy for a reseller, not for a customer, never reward a referrer.
RESELLER_NOTE_PREFIXES = ("reseller_app:", "res_cap:", "res_pkg:")
RENEWAL_NOTE_PREFIXES = ("renew:", "svc_addon:")


class RewardStatus(StrEnum):
    PENDING = "pending"
    AVAILABLE = "available"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


def _on(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "on", "yes"}


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def _setting(session: AsyncSession, key: str, shop_id: int | None) -> str:
    default = REFERRAL_REWARD_DEFAULTS.get(key, "0")
    # 0 pins the platform's setting; None would read the settings of the bot in use.
    return str(await get_setting(session, key, default, reseller_id=shop_id or 0) or default)


async def _bounded(session: AsyncSession, key: str, shop_id: int | None, bounds: tuple[int, int]) -> int:
    try:
        value = int((await _setting(session, key, shop_id)).strip())
    except ValueError:
        return 0
    low, high = bounds
    return min(max(value, low), high)


def reward_amount(base_amount: int, percent: int) -> int:
    """The reward in whole toman, rounded down."""
    if base_amount <= 0 or percent <= 0:
        return 0
    return int(base_amount) * int(percent) // 100


async def hold_days(session: AsyncSession, shop_id: int | None) -> int:
    """The shop's wait before a reward is paid, never shorter than its cancellation window."""
    days = await _bounded(session, HOLD_DAYS_KEY, shop_id, REFERRAL_REWARD_BOUNDS[HOLD_DAYS_KEY])
    if _on(await get_setting(session, ENABLED_KEY, "1", reseller_id=shop_id or 0) or "1"):
        window = await _bounded(session, WINDOW_DAYS_KEY, shop_id, CANCEL_BOUNDS[WINDOW_DAYS_KEY])
        days = max(days, window)
    return days


def _note(order: Order) -> str:
    return (order.note or "").strip()


async def _rewardable_buyer(session: AsyncSession, order: Order, shop_id: int | None) -> BotUser | None:
    """The invited buyer when ``order`` is a paid, non-trial customer purchase in the inviting shop."""
    if order.status != OrderStatus.DELIVERED.value or int(order.amount or 0) <= 0:
        return None
    if _note(order).startswith(RESELLER_NOTE_PREFIXES):
        return None
    buyer = await session.get(BotUser, int(order.user_id))
    if buyer is None or not is_referral_of_shop(buyer, shop_id) or int(buyer.referred_by_id) == int(buyer.id):
        return None
    if order.plan_id:
        plan = await session.get(Plan, int(order.plan_id))
        if plan is not None and bool(plan.is_trial):
            return None
    return buyer


async def _within_reward_terms(session: AsyncSession, order: Order, buyer: BotUser, shop_id: int | None,
                               now: datetime) -> bool:
    if _note(order).startswith(RENEWAL_NOTE_PREFIXES) and not _on(await _setting(session, RENEWALS_KEY, shop_id)):
        return False
    days = await _bounded(session, DAYS_KEY, shop_id, REFERRAL_REWARD_BOUNDS[DAYS_KEY])
    if days and buyer.created_at is not None and now - _aware(buyer.created_at) > timedelta(days=days):
        return False
    return True


async def reward_for_order(session: AsyncSession, order: Order, *,
                           now: datetime | None = None) -> ReferralReward | None:
    """Store this delivered order's referral reward once; ``None`` when it earns none."""
    now = now or datetime.now(timezone.utc)
    order_id = int(order.id)
    shop_id = int(order.reseller_id) if order.reseller_id else None
    existing = await session.scalar(select(ReferralReward).where(ReferralReward.order_id == order_id))
    if existing is not None:
        return existing
    percent = await _bounded(session, PERCENT_KEY, shop_id, REFERRAL_REWARD_BOUNDS[PERCENT_KEY])
    if percent <= 0:
        return None
    buyer = await _rewardable_buyer(session, order, shop_id)
    if buyer is None or not await _within_reward_terms(session, order, buyer, shop_id, now):
        return None
    base_amount = int(order.amount)
    amount = reward_amount(base_amount, percent)
    if amount <= 0:
        return None
    reward = ReferralReward(
        shop_id=shop_id, referrer_id=int(buyer.referred_by_id), buyer_id=int(buyer.id), order_id=order_id,
        base_amount=base_amount, percent=percent, amount=amount, status=str(RewardStatus.PENDING),
        available_at=now + timedelta(days=await hold_days(session, shop_id)),
    )
    try:
        async with session.begin_nested():
            session.add(reward)
            await session.flush()
    except IntegrityError:
        # A concurrent run stored this order's reward first.
        await session.rollback()
        return await session.scalar(select(ReferralReward).where(ReferralReward.order_id == order_id))
    await session.commit()
    return reward


async def reward_after_delivery(session: AsyncSession, order: Order) -> bool:
    """Best effort after a committed delivery: a reward failure never undoes the sale. False when it failed."""
    order_id = int(order.id)
    try:
        await reward_for_order(session, order)
    except Exception:  # noqa: BLE001 - optional reward after a committed delivery; logged
        logger.warning("referral reward failed order=%s", order_id, exc_info=True)
        await rollback_and_reload(session, order)  # the caller still reads the delivered order
        return False
    return True


async def _claim_status(session: AsyncSession, reward_id: int, *, frm: RewardStatus, to: RewardStatus,
                        at: datetime) -> bool:
    result = await session.execute(
        update(ReferralReward)
        .where(ReferralReward.id == int(reward_id), ReferralReward.status == str(frm))
        .values(status=str(to), resolved_at=at)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def credited_text(reward: ReferralReward) -> str:
    return (
        f"🎁 <b>پاداش دعوت {html.escape(format_toman(int(reward.amount)))}</b> به کیف پول شما اضافه شد\n"
        f"برای خرید دوستی که دعوت کرده بودید (سفارش #{int(reward.order_id)})"
    )


async def _credit_one(session: AsyncSession, reward_id: int, now: datetime) -> bool:
    reward = await session.get(ReferralReward, reward_id)
    if reward is None or not await _claim_status(
        session, reward_id, frm=RewardStatus.PENDING, to=RewardStatus.AVAILABLE, at=now
    ):
        return False
    referrer = await session.get(BotUser, int(reward.referrer_id))
    # One commit for the claim and the credit: a failure rolls both back and the row stays pending.
    await credit_wallet(session, referrer, int(reward.amount), f"پاداش دعوت سفارش #{int(reward.order_id)}",
                        shop_id=reward.shop_id, commit=True, idempotency_key=f"referral-reward:{reward_id}")
    return True


async def _cancel_stale(session: AsyncSession, reward_ids: set[int], now: datetime) -> None:
    """Cancel pending rewards whose purchase no longer stands; the earlier cancellation step missed them."""
    if not reward_ids:
        return
    result = await session.execute(
        update(ReferralReward)
        .where(ReferralReward.id.in_(reward_ids), ReferralReward.status == str(RewardStatus.PENDING))
        .values(status=str(RewardStatus.CANCELLED), resolved_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if result.rowcount:
        logger.warning("referral rewards cancelled at payout, purchase no longer stands: %s", sorted(reward_ids))


async def mature_rewards(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Credit every reward whose wait has passed, once each; one bad row never stops the batch."""
    now = now or datetime.now(timezone.utc)
    due_ids = list((await session.scalars(
        select(ReferralReward.id)
        .where(ReferralReward.status == str(RewardStatus.PENDING), ReferralReward.available_at <= now)
        .order_by(ReferralReward.id).limit(MATURE_BATCH)
    )).all())
    check = await check_due_rewards(session, due_ids)
    await _cancel_stale(session, check.cancel_ids, now)
    credited_ids: list[int] = []
    for reward_id in due_ids:
        if int(reward_id) in check.cancel_ids or int(reward_id) in check.wait_ids:
            continue
        try:
            if await _credit_one(session, int(reward_id), now):
                credited_ids.append(int(reward_id))
        except Exception:  # noqa: BLE001 - per-row isolation in a background job; the row stays pending
            logger.warning("referral reward credit failed reward=%s", reward_id, exc_info=True)
            await rollback_quiet(session)
    if credited_ids:
        await notify_credited(session, credited_ids)
    return len(credited_ids)


async def notify_credited(session: AsyncSession, reward_ids: list[int]) -> None:
    """Tell each referrer once, after the credits committed; notices are optional."""
    rewards = list(await session.scalars(
        select(ReferralReward).where(ReferralReward.id.in_(reward_ids)).order_by(ReferralReward.id)
        .execution_options(populate_existing=True)
    ))
    by_shop: dict[int | None, list[tuple[int, str]]] = {}
    for reward in rewards:
        by_shop.setdefault(reward.shop_id, []).append((int(reward.referrer_id), credited_text(reward)))
    for shop_id, notices in by_shop.items():
        try:
            await send_wallet_notices(session, shop_id, notices)
        except Exception:  # noqa: BLE001 - notices are optional; the money is already credited
            logger.warning("referral reward notices failed shop=%s", shop_id, exc_info=True)


async def _take_back(session: AsyncSession, reward: ReferralReward, *, reason: str, now: datetime) -> None:
    """Take a credited reward back as far as the referrer's wallet allows; the rest is recorded."""
    if not await _claim_status(session, int(reward.id), frm=RewardStatus.AVAILABLE, to=RewardStatus.REVERSED, at=now):
        return
    referrer = await session.get(BotUser, int(reward.referrer_id))
    balance = await get_wallet_balance(session, referrer, shop_id=reward.shop_id)
    recoverable = max(0, min(int(reward.amount), int(balance)))
    await session.execute(
        update(ReferralReward).where(ReferralReward.id == int(reward.id))
        .values(reversed_amount=recoverable, unrecoverable_amount=int(reward.amount) - recoverable)
        .execution_options(synchronize_session=False)
    )
    if not recoverable:
        await session.commit()
        return
    # One commit for the claim, the amounts and the debit: a failure rolls all back.
    await debit_wallet(session, referrer, recoverable,
                       f"برگشت پاداش دعوت سفارش #{int(reward.order_id)}: {reason}"[:255],
                       shop_id=reward.shop_id, commit=True, idempotency_key=f"referral-reward-reverse:{int(reward.id)}")


async def reverse_order_reward(session: AsyncSession, order_id: int, *, reason: str, refunded: bool,
                               now: datetime | None = None) -> ReferralReward | None:
    """Cancel an order's pending reward; take a credited one back only when money was refunded.

    Safe to call twice: every move is an atomic status claim.
    """
    now = now or datetime.now(timezone.utc)
    reward = await session.scalar(select(ReferralReward).where(ReferralReward.order_id == int(order_id)))
    if reward is None:
        return None
    if await _claim_status(session, int(reward.id), frm=RewardStatus.PENDING, to=RewardStatus.CANCELLED, at=now):
        await session.commit()
        return reward
    if refunded:
        await _take_back(session, reward, reason=reason, now=now)
    return reward


async def reverse_service_rewards(session: AsyncSession, service_id: int, *, reason: str, refunded: bool) -> int:
    """Rewards of the service's current period, the orders a cancellation pays back; older periods keep theirs."""
    service = await session.get(UserService, int(service_id))
    if service is None:
        return 0
    touched = 0
    for order_id in await period_order_ids(session, service):
        touched += int(await reverse_order_reward(session, order_id, reason=reason, refunded=refunded) is not None)
    return touched


async def reverse_after_void(session: AsyncSession, *, order_id: int, reason: str) -> bool:
    """Best effort after a committed payment void; logged, never raised. False when it failed."""
    try:
        await reverse_order_reward(session, int(order_id), reason=reason, refunded=True)
    except Exception:  # noqa: BLE001 - the void already committed; a failed reversal is logged
        logger.warning("referral reward reversal failed order=%s", order_id, exc_info=True)
        await rollback_quiet(session)
        return False
    return True


async def reverse_after_cancellation(session: AsyncSession, *, service_id: int, reason: str, refunded: bool) -> bool:
    """Best effort after a committed service cancellation; logged, never raised. False when it failed."""
    try:
        await reverse_service_rewards(session, int(service_id), reason=reason, refunded=refunded)
    except Exception:  # noqa: BLE001 - the cancellation already committed; a failed reversal is logged
        logger.warning("referral reward reversal failed service=%s", service_id, exc_info=True)
        await rollback_quiet(session)
        return False
    return True
