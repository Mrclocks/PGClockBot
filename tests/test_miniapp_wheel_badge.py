"""The Mini App's wheel shortcut: open only with the club and the wheel on, counting this shop's waiting spins."""

from __future__ import annotations

import unittest
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.db.models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base
from app.db.models import BotUser, LuckyWheelUserState, Role
from app.services.lucky_wheel import _utc_day, _utc_now, waiting_free_spins, wheel_on_in
from tests.postgres_support import add_shop_users, scoped_async_engine

SHOP, OTHER_SHOP = 91, 92


class WheelOpenTests(unittest.TestCase):
    def test_the_wheel_is_open_only_while_the_club_and_the_wheel_are_both_on(self) -> None:
        self.assertTrue(wheel_on_in({"loyalty_enabled": "1", "lucky_wheel_enabled": "1"}))
        self.assertFalse(wheel_on_in({"loyalty_enabled": "0", "lucky_wheel_enabled": "1"}))
        self.assertFalse(wheel_on_in({"loyalty_enabled": "1", "lucky_wheel_enabled": "0"}))
        self.assertFalse(wheel_on_in({}))


class WaitingSpinsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            customer = BotUser(telegram_id=9301, role=Role.USER.value, referral_code="BADGE1", wallet_balance=0)
            session.add(customer)
            await session.commit()
            self.customer_id = int(customer.id)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def state(self, session, shop: int | None, *, free: int, bonus: int, day: str, granted: int = 0) -> None:
        session.add(LuckyWheelUserState(user_id=self.customer_id, reseller_id=shop, free_spins_balance=free,
                                        bonus_spins_balance=bonus, spins_today=0, spins_day=day, free_spins_granted=granted))
        await session.commit()

    async def test_a_customer_who_never_spun_has_the_daily_free_spins_waiting(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=SHOP, free_spins_daily=2), 2)

    async def test_free_and_won_spins_add_up_and_a_new_day_counts_the_refill(self) -> None:
        async with self.Session() as session:
            await self.state(session, SHOP, free=0, bonus=1, day=_utc_day(), granted=2)
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=SHOP, free_spins_daily=2), 1)
        async with self.Session() as session:
            await self.state(session, None, free=0, bonus=1,
                             day=(_utc_now() - timedelta(days=1)).strftime("%Y-%m-%d"))
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=None, free_spins_daily=2), 3)

    async def test_another_shops_spins_are_never_counted(self) -> None:
        async with self.Session() as session:
            await self.state(session, OTHER_SHOP, free=5, bonus=5, day=_utc_day())
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=SHOP, free_spins_daily=0), 0)
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=None, free_spins_daily=0), 0)
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=OTHER_SHOP,
                                                      free_spins_daily=0), 10)

    async def test_reading_the_count_does_not_change_the_row(self) -> None:
        async with self.Session() as session:
            old_day = (_utc_now() - timedelta(days=1)).strftime("%Y-%m-%d")
            await self.state(session, SHOP, free=0, bonus=0, day=old_day)
            await waiting_free_spins(session, self.customer_id, shop_id=SHOP, free_spins_daily=3)
            await session.commit()
            row = (await session.scalars(
                select(LuckyWheelUserState).where(LuckyWheelUserState.user_id == self.customer_id)
                .execution_options(populate_existing=True)
            )).one()
            self.assertEqual((row.free_spins_balance, row.spins_day), (0, old_day))


if __name__ == "__main__":
    unittest.main()
