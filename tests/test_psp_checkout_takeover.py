"""A PSP attempt is asked for its link once: a second request reuses it instead of a second invoice."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentSettlement,
    PaymentStatus,
    Role,
    SettlementStatus,
)
from app.services import payment_settlement
from app.services.payment_providers.base import CheckoutResult
from app.services.payment_settlement import RACED_CHECKOUT_MESSAGE, create_psp_checkout
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine

AMOUNT = 30_000


class _SlowProvider:
    """Records each checkout it is asked for and answers after a pause, like a real gateway."""

    def __init__(self) -> None:
        self.calls = 0

    async def create_checkout(self, req) -> CheckoutResult:
        self.calls += 1
        call = self.calls
        await asyncio.sleep(0.3)
        return CheckoutResult(
            external_ref=f"ref-{call}", checkout_url=f"https://pay.test/{call}", raw={"call": call}
        )


class PspCheckoutTakeoverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await set_setting(session, "pay_psp_enabled", "1")
            await set_setting(session, "psp_provider", "mock")
            user = BotUser(telegram_id=7701, referral_code="PSP7701", role=Role.USER.value)
            session.add(user)
            await session.flush()
            order = Order(
                user_id=user.id, amount=AMOUNT, status=OrderStatus.AWAITING_RECEIPT.value,
                payment_method=PaymentMethod.PSP.value,
            )
            session.add(order)
            await session.flush()
            payment = Payment(
                order_id=order.id, user_id=user.id, amount=AMOUNT,
                method=PaymentMethod.PSP.value, status=PaymentStatus.PENDING.value,
            )
            session.add(payment)
            await session.commit()
            self.payment_id = int(payment.id)
        self.provider = _SlowProvider()
        for patcher in (
            patch.object(payment_settlement, "settlement_mock_allowed", return_value=True),
            patch.object(payment_settlement, "get_psp_adapter", return_value=self.provider),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _checkout(self) -> PaymentSettlement:
        async with self.Session() as session:
            payment = await session.get(Payment, self.payment_id)
            return await create_psp_checkout(session, payment)

    async def _set_attempt(self, *, status: str, age_seconds: int) -> None:
        async with self.Session() as session:
            await session.execute(
                update(PaymentSettlement)
                .where(PaymentSettlement.payment_id == self.payment_id)
                .values(
                    status=status, checkout_url=None,
                    updated_at=func.now() - func.make_interval(0, 0, 0, 0, 0, 0, age_seconds),
                )
            )
            await session.commit()

    async def _rows(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(
                select(func.count()).select_from(PaymentSettlement)
                .where(PaymentSettlement.payment_id == self.payment_id)
            ))

    async def test_two_retries_of_a_failed_attempt_ask_the_provider_once(self) -> None:
        await self._checkout()
        await self._set_attempt(status=SettlementStatus.FAILED.value, age_seconds=5)
        self.provider.calls = 0

        first, second = await asyncio.gather(self._checkout(), self._checkout())

        self.assertEqual(self.provider.calls, 1)
        self.assertEqual((first.id, first.checkout_url), (second.id, second.checkout_url))
        self.assertEqual(await self._rows(), 1)

    async def test_the_losing_retry_does_not_block_the_winner_from_saving_its_link(self) -> None:
        await self._checkout()
        await self._set_attempt(status=SettlementStatus.FAILED.value, age_seconds=5)
        self.provider.calls = 0
        claim = payment_settlement._take_over_psp_settlement
        both_read = asyncio.Barrier(2)

        async def overlapping_claim(session, existing, fields):
            await both_read.wait()
            claimed = await claim(session, existing, fields)
            if claimed is not None:
                # Keep the claim uncommitted until the other request waits on the same row.
                await asyncio.sleep(0.3)
            return claimed

        with patch.object(payment_settlement, "_take_over_psp_settlement", overlapping_claim):
            first, second = await asyncio.gather(self._checkout(), self._checkout())

        self.assertEqual(self.provider.calls, 1)
        self.assertEqual((first.id, first.checkout_url), (second.id, second.checkout_url))

    async def test_an_attempt_still_waiting_for_its_link_is_not_taken_over(self) -> None:
        await self._checkout()
        await self._set_attempt(status=SettlementStatus.CREATED.value, age_seconds=5)
        self.provider.calls = 0

        with patch.object(payment_settlement, "_await_open_settlement", return_value=None):
            with self.assertRaisesRegex(ValueError, RACED_CHECKOUT_MESSAGE):
                await self._checkout()

        self.assertEqual(self.provider.calls, 0)

    async def test_an_abandoned_attempt_gets_a_new_link(self) -> None:
        await self._checkout()
        await self._set_attempt(status=SettlementStatus.CREATED.value, age_seconds=600)
        self.provider.calls = 0

        settlement = await self._checkout()

        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(settlement.status, SettlementStatus.AWAITING.value)
        self.assertTrue(settlement.checkout_url)
        self.assertEqual(await self._rows(), 1)


if __name__ == "__main__":
    unittest.main()
