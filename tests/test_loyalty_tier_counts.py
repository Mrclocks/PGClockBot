"""Customers on each level of the club: one shop's own, by the same rule that gives a customer the level."""

from __future__ import annotations

from app.db.models import BotUser, LoyaltyTier, ShopPoints
from app.services.loyalty_tier_counts import tier_counts, tier_medals
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP, OTHER = 41, 42


class TierCountTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=n, telegram_id=900 + n, referral_code=f"c{n}", role="user", reseller_id=SHOP, points_balance=points, is_demo=n == 4)
                for n, points in ((1, 0), (2, 50), (3, 5000), (4, 5000), (5, 100))
            ])
            await session.flush()
            session.add_all([
                ShopPoints(user_id=1, reseller_id=SHOP, balance=150), ShopPoints(user_id=2, reseller_id=SHOP, balance=0),
                ShopPoints(user_id=3, reseller_id=SHOP, balance=20), ShopPoints(user_id=4, reseller_id=SHOP, balance=900),
                ShopPoints(user_id=3, reseller_id=OTHER, balance=9000),
            ])
            await session.commit()

    def tiers(self) -> list[LoyaltyTier]:
        return [
            LoyaltyTier(id=3, name="طلا", min_points=1000, sort_order=3, enabled=True),
            LoyaltyTier(id=1, name="برنز", min_points=0, sort_order=1, enabled=True),
            LoyaltyTier(id=2, name="نقره", min_points=100, sort_order=2, enabled=True),
            LoyaltyTier(id=4, name="الماس", min_points=2000, sort_order=4, enabled=False),
        ]

    async def test_a_shop_counts_only_its_own_points_and_no_sample_customer(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await tier_counts(session, self.tiers(), shop_id=SHOP), {1: 1, 2: 1})
            self.assertEqual(await tier_counts(session, self.tiers(), shop_id=OTHER), {3: 1})

    async def test_the_platform_counts_its_own_points_and_skips_a_level_that_is_off(self) -> None:
        async with self.Session() as session:
            counts = await tier_counts(session, self.tiers(), shop_id=None)
        self.assertEqual(counts, {1: 1, 2: 1, 3: 1})
        medals = tier_medals(self.tiers(), counts)
        self.assertEqual([(m.name, m.rank, m.customers, m.enabled) for m in medals],
                         [("برنز", 1, 1, True), ("نقره", 2, 1, True), ("طلا", 3, 1, True), ("الماس", 4, 0, False)])

    async def test_without_a_level_nothing_is_counted(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await tier_counts(session, [], shop_id=SHOP), {})
