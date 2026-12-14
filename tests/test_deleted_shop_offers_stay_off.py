"""Deleting a shop never turns its gift codes, rewards, prizes or earn rules into platform ones.

A NULL shop means the platform. Before, deleting a shop owner cleared the shop link of its wallet
gift codes, loyalty rewards, wheel prizes and earn rules and left them live, so anyone knowing a
shop's code could redeem it in the main bot for platform wallet credit.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, ChargeCode, LoyaltyReward, LuckyWheelPrize, PointsRule
from app.services.charge_codes import redeem_charge_code
from app.services.gift_codes import create_gift_code
from app.services.users import delete_bot_user
from tests.postgres_support import scoped_async_engine

SHOP_ID = 50
CUSTOMER_ID = 51


class DeletedShopOffersTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all(
                [
                    BotUser(id=SHOP_ID, telegram_id=SHOP_ID, referral_code="shop50"),
                    BotUser(id=CUSTOMER_ID, telegram_id=CUSTOMER_ID, referral_code="cust51"),
                ]
            )
            await session.commit()
            await create_gift_code(
                session, code="SHOPGIFT", reseller_id=SHOP_ID, kind="wallet", amount=500_000, max_uses=100,
            )
            session.add_all(
                [
                    LoyaltyReward(
                        name="credit", reward_type="wallet_credit", reward_value=100_000, points_cost=1,
                        reseller_id=SHOP_ID,
                    ),
                    LuckyWheelPrize(label="credit", prize_type="wallet_credit", prize_value=100_000, reseller_id=SHOP_ID),
                    PointsRule(name="buy", event_key="purchase", amount=1_000, reseller_id=SHOP_ID),
                ]
            )
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _delete_shop(self) -> None:
        async with self.Session() as session:
            with patch("app.services.users.get_settings") as settings, patch("app.services.pasarguard.get_pg") as pg:
                settings.return_value.admin_ids = []
                pg.return_value = AsyncMock()
                await delete_bot_user(session, SHOP_ID, delete_pg_services=False, delete_pg_admin=False)

    async def test_a_deleted_shops_gift_code_does_not_credit_the_platform_wallet(self) -> None:
        await self._delete_shop()

        async with self.Session() as session:
            customer = await session.get(BotUser, CUSTOMER_ID)
            with self.assertRaises(ValueError):
                await redeem_charge_code(session, user=customer, code="SHOPGIFT")
            await session.rollback()
            customer = await session.get(BotUser, CUSTOMER_ID)
            self.assertEqual(int(customer.wallet_balance or 0), 0)

    async def test_the_shops_offers_are_switched_off_not_made_platform_ones(self) -> None:
        await self._delete_shop()

        async with self.Session() as session:
            code = (await session.execute(select(ChargeCode))).scalar_one()
            self.assertEqual((code.reseller_id, code.is_active), (None, False))
            reward = (await session.execute(select(LoyaltyReward))).scalar_one()
            self.assertEqual((reward.reseller_id, reward.enabled, reward.archived), (None, False, True))
            prize = (await session.execute(select(LuckyWheelPrize))).scalar_one()
            self.assertEqual((prize.reseller_id, prize.enabled, prize.archived), (None, False, True))
            self.assertEqual((await session.execute(select(func.count(PointsRule.id)))).scalar_one(), 0)

    async def test_platform_offers_are_left_as_they_are(self) -> None:
        async with self.Session() as session:
            await create_gift_code(session, code="PLATFORM", kind="wallet", amount=1_000, max_uses=1)
        await self._delete_shop()

        async with self.Session() as session:
            code = (await session.execute(select(ChargeCode).where(ChargeCode.code == "PLATFORM"))).scalar_one()
            self.assertTrue(code.is_active)
