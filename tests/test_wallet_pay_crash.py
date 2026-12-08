"""A wallet purchase interrupted between the debit and the payment row leaves the balance intact."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order
from app.services.orders import pay_with_wallet
from tests.test_paid_order_undelivered import UndeliveredPaidOrderTestCase

BALANCE = 1_000
PRICE = 400


class WalletPayCrashTests(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.session.execute(update(BotUser).where(BotUser.id == 1).values(wallet_balance=BALANCE))
        self.session.add(Order(id=70, user_id=1, plan_id=1, amount=PRICE, status="pending"))
        await self.session.commit()

    async def test_a_crash_before_the_payment_row_keeps_the_money(self) -> None:
        order = await self.session.get(Order, 70)
        user = await self.session.get(BotUser, 1)
        # A cancelled task stands in for a crash: no except-Exception handler gets to refund.
        with patch("app.services.orders.Payment", side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await pay_with_wallet(self.session, order, user)
        await self.session.rollback()
        async with AsyncSession(bind=self.engine) as fresh:
            balance = await fresh.scalar(select(BotUser.wallet_balance).where(BotUser.id == 1))
        self.assertEqual(balance, BALANCE)
