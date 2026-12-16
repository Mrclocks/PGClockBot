"""Changes to the loyalty club's rules, rewards, tiers and wheel prizes, one field at a time.

The same rules the web club page applies, for the bots: every row is looked up inside the
manager's scope (``None`` = the platform, otherwise the shop), numbers are range-checked, a
service reward's plan must be one the shop can give, and a switch is set to an explicit value
so repeating it changes nothing. Tiers are platform-wide; callers allow them to the platform only.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LoyaltyReward, LoyaltyTier, LuckyWheelPrize, PointsRule
from app.services.loyalty import REWARD_TYPE_LABELS
from app.services.lucky_wheel import MAX_PRIZE_VALUE, MAX_WEIGHT, PRIZE_TYPE_LABELS, prize_in_scope, upsert_prize
from app.services.prize_gifts import PRIZE_SERVICE, staff_prize_value

MAX_POINTS = 1_000_000
MAX_MONEY = 1_000_000_000
MAX_GB = 100_000
MAX_HOURS = 8_760
MAX_MULTIPLIER_PERCENT = 1_000
MAX_NAME = 128
MAX_TIER_NAME = 64
DISCOUNT_PERCENT = "discount_percent"

# Number fields: (label, lowest, highest). A 0 in an optional field (max_reward, max_points) means "none".
RULE_NUMBERS: dict[str, tuple[str, int, int]] = {
    "amount": ("امتیاز", 0, MAX_POINTS),
    "min_purchase_toman": ("حداقل خرید (تومان)", 0, MAX_MONEY),
    "min_purchase_gb": ("حداقل حجم خرید (گیگ)", 0, MAX_GB),
    "cooldown_hours": ("فاصله تا امتیاز بعدی (ساعت)", 0, MAX_HOURS),
    "max_reward": ("سقف امتیاز هر بار (۰ = بدون سقف)", 0, MAX_POINTS),
}
# What 0 means in the optional number fields, offered as a button in the bot.
ZERO_MEANINGS = {"max_reward": "بدون سقف", "max_points": "بی‌سقف"}
RULE_FLAGS = frozenset({"enabled", "first_time_only"})
RULE_MODES = frozenset({"fixed", "per_gb"})
REWARD_NUMBERS: dict[str, tuple[str, int, int]] = {
    "points_cost": ("هزینه (امتیاز)", 1, MAX_POINTS),
    "reward_value": ("مقدار جایزه", 1, MAX_PRIZE_VALUE),
}
TIER_NUMBERS: dict[str, tuple[str, int, int]] = {
    "min_points": ("حداقل امتیاز", 0, MAX_POINTS),
    "max_points": ("حداکثر امتیاز (۰ = بی‌سقف)", 0, MAX_POINTS),
    "multiplier_percent": ("ضریب امتیاز (درصد)", 0, MAX_MULTIPLIER_PERCENT),
}
PRIZE_NUMBERS: dict[str, tuple[str, int, int]] = {
    "weight": ("وزن (شانس نسبی)", 1, MAX_WEIGHT),
    "prize_value": ("مقدار جایزه", 1, MAX_PRIZE_VALUE),
}


@dataclass(frozen=True, slots=True)
class RewardInput:
    name: str
    reward_type: str
    reward_value: int
    points_cost: int


@dataclass(frozen=True, slots=True)
class PrizeInput:
    label: str
    prize_type: str
    prize_value: int
    weight: int


def checked_number(table: dict[str, tuple[str, int, int]], field: str, value: int) -> int:
    if field not in table:
        raise ValueError("فیلد نامعتبر است")
    label, low, high = table[field]
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"«{label}» خارج از بازهٔ مجاز است")
    return value


def clean_name(raw: str, *, limit: int = MAX_NAME) -> str:
    text = str(raw or "").strip()
    if not 1 <= len(text) <= limit:
        raise ValueError(f"نام باید بین ۱ تا {limit} نویسه باشد")
    return text


def _owned(model, scope: int | None):
    return model.reseller_id.is_(None) if scope is None else model.reseller_id == int(scope)


async def _scoped_row(session: AsyncSession, model, scope: int | None, row_id: int, missing: str):
    row = await session.scalar(select(model).where(model.id == int(row_id), _owned(model, scope)))
    if row is None:
        raise ValueError(missing)
    return row


# ---- points rules ------------------------------------------------------------------------------


async def _rule(session: AsyncSession, scope: int | None, rule_id: int) -> PointsRule:
    return await _scoped_row(session, PointsRule, scope, rule_id, "قانون پیدا نشد")


async def set_rule_number(session: AsyncSession, scope: int | None, rule_id: int, field: str, value: int) -> None:
    value = checked_number(RULE_NUMBERS, field, value)
    rule = await _rule(session, scope, rule_id)
    setattr(rule, field, (value or None) if field == "max_reward" else value)
    await session.commit()


async def set_rule_flag(session: AsyncSession, scope: int | None, rule_id: int, field: str, on: bool) -> None:
    if field not in RULE_FLAGS:
        raise ValueError("فیلد نامعتبر است")
    rule = await _rule(session, scope, rule_id)
    setattr(rule, field, bool(on))
    await session.commit()


async def set_rule_mode(session: AsyncSession, scope: int | None, rule_id: int, mode: str) -> None:
    if mode not in RULE_MODES:
        raise ValueError("نحوهٔ محاسبه نامعتبر است")
    rule = await _rule(session, scope, rule_id)
    rule.amount_mode = mode
    await session.commit()


# ---- club rewards ------------------------------------------------------------------------------


def _check_reward_value(reward_type: str, value: int) -> None:
    if reward_type == DISCOUNT_PERCENT and value > 100:
        raise ValueError("درصد تخفیف حداکثر ۱۰۰ است")


async def create_reward(session: AsyncSession, scope: int | None, data: RewardInput) -> LoyaltyReward:
    if data.reward_type not in REWARD_TYPE_LABELS:
        raise ValueError("نوع جایزه نامعتبر است")
    cost = checked_number(REWARD_NUMBERS, "points_cost", data.points_cost)
    value = checked_number(REWARD_NUMBERS, "reward_value", data.reward_value)
    _check_reward_value(data.reward_type, value)
    value = await staff_prize_value(session, shop_id=scope, prize_type=data.reward_type, value=value)
    reward = LoyaltyReward(
        name=clean_name(data.name), reward_type=data.reward_type, reward_value=value, points_cost=cost,
        enabled=True, archived=False, sort_order=100, reseller_id=scope,
    )
    session.add(reward)
    await session.commit()
    return reward


async def _reward(session: AsyncSession, scope: int | None, reward_id: int) -> LoyaltyReward:
    reward = await _scoped_row(session, LoyaltyReward, scope, reward_id, "جایزه پیدا نشد")
    if reward.archived:
        raise ValueError("جایزه پیدا نشد")
    return reward


async def set_reward_number(session: AsyncSession, scope: int | None, reward_id: int, field: str, value: int) -> None:
    value = checked_number(REWARD_NUMBERS, field, value)
    reward = await _reward(session, scope, reward_id)
    if field == "reward_value":
        if reward.reward_type == PRIZE_SERVICE:
            raise ValueError("پلن جایزهٔ سرویس از وب‌پنل عوض می‌شود")
        _check_reward_value(reward.reward_type, value)
    setattr(reward, field, value)
    await session.commit()


async def set_reward_name(session: AsyncSession, scope: int | None, reward_id: int, name: str) -> None:
    reward = await _reward(session, scope, reward_id)
    reward.name = clean_name(name)
    await session.commit()


async def set_reward_enabled(session: AsyncSession, scope: int | None, reward_id: int, on: bool) -> None:
    reward = await _reward(session, scope, reward_id)
    reward.enabled = bool(on)
    await session.commit()


async def archive_reward(session: AsyncSession, scope: int | None, reward_id: int) -> None:
    """Archived rewards leave the customer list; past redemptions keep their record."""
    reward = await _scoped_row(session, LoyaltyReward, scope, reward_id, "جایزه پیدا نشد")
    reward.archived = True
    reward.enabled = False
    await session.commit()


# ---- tiers (platform only) ---------------------------------------------------------------------


async def _tier(session: AsyncSession, tier_id: int) -> LoyaltyTier:
    tier = await session.get(LoyaltyTier, int(tier_id))
    if tier is None:
        raise ValueError("سطح پیدا نشد")
    return tier


async def set_tier_number(session: AsyncSession, tier_id: int, field: str, value: int) -> None:
    value = checked_number(TIER_NUMBERS, field, value)
    tier = await _tier(session, tier_id)
    if field == "multiplier_percent":
        tier.multiplier_bps = value * 100
    elif field == "max_points":
        tier.max_points = value or None
    else:
        tier.min_points = value
    if tier.max_points is not None and tier.max_points < tier.min_points:
        await session.rollback()
        raise ValueError("حداکثر امتیاز نباید از حداقل کمتر باشد")
    await session.commit()


async def set_tier_name(session: AsyncSession, tier_id: int, name: str) -> None:
    tier = await _tier(session, tier_id)
    tier.name = clean_name(name, limit=MAX_TIER_NAME)
    await session.commit()


async def set_tier_enabled(session: AsyncSession, tier_id: int, on: bool) -> None:
    tier = await _tier(session, tier_id)
    tier.enabled = bool(on)
    await session.commit()


# ---- lucky wheel prizes ------------------------------------------------------------------------


async def create_prize(session: AsyncSession, scope: int | None, data: PrizeInput) -> LuckyWheelPrize:
    if data.prize_type not in PRIZE_TYPE_LABELS:
        raise ValueError("نوع جایزه نامعتبر است")
    weight = checked_number(PRIZE_NUMBERS, "weight", data.weight)
    value = 0 if data.prize_type == "none" else checked_number(PRIZE_NUMBERS, "prize_value", data.prize_value)
    return await upsert_prize(
        session, reseller_id=scope, label=clean_name(data.label), prize_type=data.prize_type,
        prize_value=value, weight=weight, sort_order=100, enabled=True,
    )


async def _prize(session: AsyncSession, scope: int | None, prize_id: int) -> LuckyWheelPrize:
    prize = await session.get(LuckyWheelPrize, int(prize_id))
    if prize is None or prize.archived or not prize_in_scope(prize, scope):
        raise ValueError("جایزه پیدا نشد")
    return prize


async def _save_prize(session: AsyncSession, scope: int | None, prize: LuckyWheelPrize, **changes: object) -> None:
    """Rewrite the prize through ``upsert_prize`` so the wheel's own checks run on every change."""
    current = {
        "label": prize.label, "prize_value": prize.prize_value, "weight": prize.weight,
        "sort_order": prize.sort_order, "enabled": prize.enabled, "max_wins_global": prize.max_wins_global,
        "max_wins_per_user": prize.max_wins_per_user, "min_purchase_toman": prize.min_purchase_toman,
        "max_discount_toman": prize.max_discount_toman, "expires_days": prize.expires_days,
    }
    await upsert_prize(
        session, reseller_id=scope, prize_id=int(prize.id), prize_type=prize.prize_type, **{**current, **changes},
    )


async def set_prize_number(session: AsyncSession, scope: int | None, prize_id: int, field: str, value: int) -> None:
    value = checked_number(PRIZE_NUMBERS, field, value)
    prize = await _prize(session, scope, prize_id)
    if field == "prize_value" and prize.prize_type in {"none", PRIZE_SERVICE}:
        raise ValueError("این جایزه مقدار عددی ندارد")
    await _save_prize(session, scope, prize, **{field: value})


async def set_prize_label(session: AsyncSession, scope: int | None, prize_id: int, label: str) -> None:
    prize = await _prize(session, scope, prize_id)
    await _save_prize(session, scope, prize, label=clean_name(label))


async def set_prize_enabled(session: AsyncSession, scope: int | None, prize_id: int, on: bool) -> None:
    prize = await _prize(session, scope, prize_id)
    await _save_prize(session, scope, prize, enabled=bool(on))
