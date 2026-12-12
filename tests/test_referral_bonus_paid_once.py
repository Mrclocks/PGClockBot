"""The referrer's bonus for an invited buyer is paid once, also when two orders deliver at the same time."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, Order, OrderStatus, Plan, WalletTransaction
from app.services import orders as orders_mod
from app.services.users import set_setting
from app.services.wallet import credit_wallet
from tests.postgres_support import scoped_async_engine

BONUS = 25_000
REFERRER_ID = 61
BUYER_ID = 62


class ReferralBonusPaidOnceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all(
                [
                    BotUser(id=REFERRER_ID, telegram_id=REFERRER_ID, referral_code="ref61"),
                    BotUser(id=BUYER_ID, telegram_id=BUYER_ID, referral_code="buy62", referred_by_id=REFERRER_ID),
                    Plan(id=1, name="paid", price=100_000, duration_days=30),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    Order(id=order_id, user_id=BUYER_ID, plan_id=1, amount=100_000, status=OrderStatus.DELIVERED.value)
                    for order_id in (1, 2)
                ]
            )
            await set_setting(session, "referral_bonus", str(BONUS))
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _pay_bonus_for(self, order_id: int) -> int:
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            await orders_mod._maybe_pay_referral_bonus(session, order)
            # The loyalty and cashback steps that follow keep reading the order.
            return int(order.amount)

    async def test_two_orders_delivered_at_once_pay_the_bonus_once(self) -> None:
        barrier = asyncio.Barrier(2)

        async def credit_after_both_checked(*args, **kwargs):
            # Both deliveries have looked for an earlier bonus and found none.
            await barrier.wait()
            return await credit_wallet(*args, **kwargs)

        with patch.object(orders_mod, "credit_wallet", credit_after_both_checked):
            amounts = await asyncio.wait_for(
                asyncio.gather(self._pay_bonus_for(1), self._pay_bonus_for(2)), timeout=30
            )

        self.assertEqual(amounts, [100_000, 100_000])
        async with self.Session() as session:
            referrer = await session.get(BotUser, REFERRER_ID)
            self.assertEqual(int(referrer.wallet_balance or 0), BONUS)
            paid = await session.scalar(
                select(func.count(WalletTransaction.id)).where(WalletTransaction.user_id == REFERRER_ID)
            )
            self.assertEqual(paid, 1)

    async def test_a_later_order_does_not_pay_the_bonus_again(self) -> None:
        await self._pay_bonus_for(1)
        await self._pay_bonus_for(2)

        async with self.Session() as session:
            referrer = await session.get(BotUser, REFERRER_ID)
            self.assertEqual(int(referrer.wallet_balance or 0), BONUS)
