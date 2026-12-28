"""How many customers of a shop stand on each level of its club, for the «سطوح» page."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, LoyaltyTier, ShopPoints
from app.services.demo_users import non_demo_customer


@dataclass(frozen=True, slots=True)
class TierMedal:
    """One level as a medal; ``rank`` counts from the lowest level."""

    name: str
    rank: int
    customers: int
    enabled: bool


def _by_points(tiers: Sequence[LoyaltyTier]) -> list[LoyaltyTier]:
    return sorted(tiers, key=lambda tier: (int(tier.min_points), int(tier.sort_order or 0)))


async def tier_counts(session: AsyncSession, tiers: Sequence[LoyaltyTier], *, shop_id: int | None) -> dict[int, int]:
    """Customers with points in this shop by the enabled level they stand on, the rule of ``loyalty.get_tier_for_points``."""
    levels = [tier for tier in _by_points(tiers) if tier.enabled]
    if not levels:
        return {}
    if shop_id is None:
        balance = BotUser.points_balance
        source = select(balance.label("points")).where(balance > 0, BotUser.is_demo.is_(False))
    else:
        balance = ShopPoints.balance
        source = select(balance.label("points")).where(
            balance > 0, ShopPoints.reseller_id == int(shop_id), non_demo_customer(ShopPoints.user_id)
        )
    points = source.subquery().c.points
    # The highest level whose floor is reached; below the first floor everybody still stands on the first level.
    level = case(*[(points >= int(tier.min_points), int(tier.id)) for tier in reversed(levels)], else_=int(levels[0].id))
    rows = await session.execute(select(level.label("level"), func.count()).group_by("level"))
    return {int(tier_id): int(count) for tier_id, count in rows.all()}


def tier_medals(tiers: Sequence[LoyaltyTier], counts: dict[int, int]) -> list[TierMedal]:
    """The levels from the lowest up."""
    return [
        TierMedal(name=tier.name, rank=rank, customers=counts.get(int(tier.id), 0), enabled=bool(tier.enabled))
        for rank, tier in enumerate(_by_points(tiers), start=1)
    ]
