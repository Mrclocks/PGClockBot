"""A total cap on a wheel prize or a club reward holds when customers win or redeem at the same moment."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, LoyaltyReward, LuckyWheelPrize, LuckyWheelSpin, RewardRedemption, WalletTransaction
from app.services import lucky_wheel
from app.services.loyalty import redeem_reward
from tests.postgres_support import scoped_async_engine

CUSTOMERS = 8


class RewardCapTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine(pool_size=CUSTOMERS + 2)
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=i, telegram_id=100 + i, referral_code=f"c{i}", role="user", points_balance=500)
                for i in range(1, CUSTOMERS + 1)
            ])
            await session.commit()
        real_settings = lucky_wheel.get_wheel_settings

        async def open_wheel(*args, **kwargs):
            return {**await real_settings(*args, **kwargs), "spin_cost": 100, "free_spins_daily": 0,
                    "cooldown_seconds": 0, "interval_days": 0, "min_wallet": 0, "daily_limit": 0}

        for name, value in (("wheel_feature_enabled", AsyncMock(return_value=True)), ("get_wheel_settings", open_wheel)):
            patcher = patch.object(lucky_wheel, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def add_prize(self, label: str, value: int, *, weight: int, cap: int | None) -> int:
        async with self.Session() as session:
            prize = LuckyWheelPrize(label=label, prize_type="wallet_credit", prize_value=value, weight=weight,
                                    max_wins_global=cap, enabled=True)
            session.add(prize)
            await session.commit()
            return int(prize.id)

    async def spin(self, user_id: int) -> int | None:
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            try:
                return (await lucky_wheel.spin(session, user, idempotency_key=f"k{user_id}")).prize_value
            except ValueError:
                self.assertIsNotNone(user.points_balance, "the caller can still read the customer")
                return None

    async def test_one_winner_prize_has_one_winner(self) -> None:
        big = await self.add_prize("big", 100_000, weight=1_000_000, cap=1)
        await self.add_prize("small", 1_000, weight=1, cap=None)
        won = await asyncio.gather(*(self.spin(i) for i in range(1, CUSTOMERS + 1)))
        self.assertEqual(sorted(won, reverse=True), [100_000] + [1_000] * (CUSTOMERS - 1))
        async with self.Session() as session:
            self.assertEqual((await session.get(LuckyWheelPrize, big)).win_count, 1)

    async def test_a_spin_without_a_prize_left_costs_nothing(self) -> None:
        await self.add_prize("only", 5_000, weight=1, cap=1)
        won = await asyncio.gather(*(self.spin(i) for i in range(1, CUSTOMERS + 1)))
        self.assertEqual([value for value in won if value], [5_000])
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(LuckyWheelSpin.id))), 1)
            balances = list(await session.scalars(select(BotUser.points_balance)))
        self.assertEqual(sorted(balances), [400] + [500] * (CUSTOMERS - 1))

    async def test_a_reward_read_before_redeeming_still_honours_its_total_cap(self) -> None:
        async with self.Session() as session:
            session.add(LoyaltyReward(id=1, name="once", reward_type="wallet_credit", reward_value=20_000,
                                      points_cost=100, enabled=True, archived=False, redemption_count=0,
                                      max_redemptions_global=1))
            await session.commit()
        everyone_read = asyncio.Barrier(CUSTOMERS)

        async def redeem(user_id: int) -> bool:
            async with self.Session() as session:
                user = await session.get(BotUser, user_id)
                shown = await session.get(LoyaltyReward, 1)  # the club page reads the reward before redeeming
                await everyone_read.wait()
                try:
                    await redeem_reward(session, user, 1, idempotency_key=f"r{user_id}")
                except ValueError:
                    return False
                return shown is not None

        done = await asyncio.gather(*(redeem(i) for i in range(1, CUSTOMERS + 1)))
        self.assertEqual(sum(done), 1)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(RewardRedemption.id))), 1)
            self.assertEqual(await session.scalar(select(func.count(WalletTransaction.id))), 1)


if __name__ == "__main__":
    unittest.main()
