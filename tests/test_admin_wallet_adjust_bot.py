"""On the bot, the Owner raises or lowers a customer's wallet with a positive amount and a reason."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.db.models import BotUser
from tests.chat_sim import ChatSim
from tests.postgres_support import add_rows

CUSTOMER = 11


class BotWalletAdjustTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6701)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11", wallet_balance=10_000)])
            await session.commit()
        await self.sim.type("/start")

    async def adjust(self, direction: str, amount: str) -> int:
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, f"adm:users:{direction}:{CUSTOMER}")
        await self.sim.type(amount)
        await self.sim.type("اصلاح موجودی")
        async with self.sim.Session() as session:
            return int((await session.get(BotUser, CUSTOMER)).wallet_balance)

    async def test_the_customer_card_offers_both_directions(self) -> None:
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, f"adm:users:view:{CUSTOMER}")
        callbacks = {data for shown in self.sim.telegram.visible() for row in shown.inline for _, data in row}
        self.assertLessEqual({f"adm:users:wcredit:{CUSTOMER}", f"adm:users:wdebit:{CUSTOMER}"}, callbacks)

    async def test_the_debit_button_lowers_the_wallet(self) -> None:
        self.assertEqual(await self.adjust("wdebit", "4000"), 6_000)

    async def test_the_credit_button_raises_the_wallet(self) -> None:
        self.assertEqual(await self.adjust("wcredit", "4000"), 14_000)

    async def test_a_signed_amount_is_refused(self) -> None:
        self.assertEqual(await self.adjust("wdebit", "-4000"), 10_000)
