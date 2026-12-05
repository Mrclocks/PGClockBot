"""Per-customer caps on open wallet top-ups, on every path that creates one."""

from __future__ import annotations

import asyncio
import json
import unittest

from sqlalchemy import func, select

from app.db.models import BotUser, Payment, PaymentStatus
from app.services.orders import create_wallet_topup
from app.services.payment_limits import OPEN_TOPUP_LIMIT, PaymentLimitError
from app.services.users import set_setting
from tests.chat_sim import ChatSim
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users

CUSTOMER = 11
OTHER_CUSTOMER = 12
SHOP = 41
OTHER_SHOP = 42
AMOUNT = 50_000
CARD = {"id": "c1", "number": "6037991111111111", "holder": "Shop", "enabled": True}


def _topup(user_id: int, shop_id: int | None, *, receipt: str | None = None) -> Payment:
    return Payment(
        user_id=user_id,
        amount=AMOUNT,
        method="card",
        status=PaymentStatus.PENDING.value,
        is_wallet_topup=True,
        wallet_shop_id=shop_id,
        receipt_file_id=receipt,
    )


class OpenTopupLimitTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11"),
                BotUser(id=OTHER_CUSTOMER, telegram_id=7012, referral_code="c12"),
            ])
            await session.commit()

    async def _seed(self, *rows: Payment) -> None:
        async with self.Session() as session:
            await add_rows(session, rows)
            await session.commit()

    async def _create(self, user_id: int = CUSTOMER, shop_id: int | None = SHOP) -> Payment:
        async with self.Session() as session:
            return await create_wallet_topup(session, user_id, AMOUNT, wallet_shop_id=shop_id)

    async def _open_count(self, user_id: int = CUSTOMER) -> int:
        async with self.Session() as session:
            return int(await session.scalar(
                select(func.count()).select_from(Payment).where(Payment.user_id == user_id)
            ))

    async def test_a_top_up_past_the_open_limit_is_refused(self) -> None:
        for _ in range(OPEN_TOPUP_LIMIT):
            await self._create()

        with self.assertRaises(PaymentLimitError):
            await self._create()
        self.assertEqual(await self._open_count(), OPEN_TOPUP_LIMIT)

    async def test_top_ups_of_another_purse_or_customer_do_not_count(self) -> None:
        await self._seed(
            *(_topup(CUSTOMER, OTHER_SHOP) for _ in range(OPEN_TOPUP_LIMIT)),
            *(_topup(CUSTOMER, None) for _ in range(OPEN_TOPUP_LIMIT)),
            *(_topup(OTHER_CUSTOMER, SHOP) for _ in range(OPEN_TOPUP_LIMIT)),
        )

        payment = await self._create()

        self.assertEqual(payment.wallet_shop_id, SHOP)

    async def test_a_top_up_with_its_receipt_sent_frees_its_place(self) -> None:
        await self._seed(*(_topup(CUSTOMER, SHOP, receipt=f"photo{i}") for i in range(OPEN_TOPUP_LIMIT)))

        payment = await self._create()

        self.assertIsNone(payment.receipt_file_id)

    async def test_concurrent_top_ups_cannot_both_take_the_last_place(self) -> None:
        await self._seed(*(_topup(CUSTOMER, SHOP) for _ in range(OPEN_TOPUP_LIMIT - 1)))

        results = await asyncio.gather(self._create(), self._create(), return_exceptions=True)

        refused = [r for r in results if isinstance(r, PaymentLimitError)]
        self.assertEqual(len(refused), 1, results)
        self.assertEqual(await self._open_count(), OPEN_TOPUP_LIMIT)


class BotTopupLimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = ChatSim(5812)
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await set_setting(session, "pay_card_enabled", "1")
            await set_setting(session, "payment_cards", json.dumps([CARD]))
            await set_setting(session, "wallet_topup_presets", "50000,100000")
            await session.commit()
        await self.sim.type("/start")

    async def _card_topup(self) -> None:
        keyboard = self.sim.telegram.keyboard_carriers()[-1].keyboard
        wallet = next(label for row in keyboard for label in row if "کیف پول" in label)
        await self.sim.type(wallet)
        await self.sim.tap("شارژ")
        await self.sim.tap(self.sim.telegram.visible()[-1].inline[0][0][0])
        await self.sim.tap("کارت")

    async def test_the_bot_refuses_a_card_top_up_past_the_open_limit(self) -> None:
        for _ in range(OPEN_TOPUP_LIMIT + 1):
            await self._card_topup()

        async with self.sim.Session() as session:
            count = await session.scalar(select(func.count()).select_from(Payment))
        self.assertEqual(count, OPEN_TOPUP_LIMIT, self.sim.screen())
        self.assertIn("شارژ پرداخت‌نشده", self.sim.telegram.alerts[-1])


if __name__ == "__main__":
    unittest.main()
