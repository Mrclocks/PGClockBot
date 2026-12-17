"""Automatic receipt approval obeys the same shop rule on every path, and never takes a top-up."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, Payment, PaymentReceiptFingerprint, Plan, Role
from app.services import receipt_risk as risk
from app.services import receipts
from app.services.users import clear_settings_cache, set_setting
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 5, 6
AMOUNT = 100_000


class PolicyTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.counter = 0
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=5, referral_code="a", role=Role.RESELLER.value),
                BotUser(id=SHOP_B, telegram_id=6, referral_code="b", role=Role.RESELLER.value),
                Plan(id=1, name="p", price=AMOUNT),
            ])
            await session.commit()
        clear_settings_cache()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def settings(self, shop: int | None, **values: str) -> None:
        async with self.Session() as session:
            for key, value in {"auto_approve_payments": "1", **values}.items():
                await set_setting(session, key, value, reseller_id=shop)
            await session.commit()
        clear_settings_cache()

    async def customer(self, *, blocked: bool = False) -> int:
        async with self.Session() as session:
            self.counter += 1
            user = BotUser(telegram_id=9000 + self.counter, referral_code=f"c{self.counter}", is_blocked=blocked)
            session.add(user)
            await session.commit()
            return int(user.id)

    async def delivered_order(self, user_id: int, *, shop: int | None) -> None:
        async with self.Session() as session:
            session.add(Order(user_id=user_id, plan_id=1, amount=AMOUNT, status="delivered", reseller_id=shop))
            await session.commit()

    async def receipt(
        self, user_id: int, *, shop: int | None = SHOP_A, amount: int = AMOUNT, note: str | None = None,
        topup: bool = False, image: str | None = "own",
    ) -> int:
        async with self.Session() as session:
            order_id = None
            if not topup:
                order = Order(user_id=user_id, plan_id=1, amount=amount, status="awaiting_approval",
                              reseller_id=shop, note=note)
                session.add(order)
                await session.flush()
                order_id = order.id
            payment = Payment(user_id=user_id, order_id=order_id, amount=amount, method="card", status="pending",
                              receipt_file_id="F", is_wallet_topup=topup, wallet_shop_id=shop if topup else None)
            session.add(payment)
            await session.flush()
            if image is not None:
                self.counter += 1
                unique = image if image != "own" else f"own-{self.counter}"
                session.add(PaymentReceiptFingerprint(payment_id=payment.id, file_unique_id=unique, sha256=None))
            await session.commit()
            return int(payment.id)

    async def process(self, payment_id: int, *, receipt_risk: risk.ReceiptRisk | None = None) -> bool:
        """True when the receipt was approved without a person."""
        approve = AsyncMock(return_value=None)
        with patch.object(receipts, "auto_approve_receipt", approve), \
                patch.object(receipts, "notify_pending_approval", AsyncMock()) as review, \
                patch.object(receipts, "notify_new_order", AsyncMock()):
            async with self.Session() as session:
                payment = await session.get(Payment, payment_id)
                await receipts.process_receipt(session, payment, bot=AsyncMock(), user_tg_id=1, risk=receipt_risk)
        self.assertNotEqual(approve.await_count, review.await_count)
        return approve.await_count == 1


class TopUpTests(PolicyTestCase):
    async def test_a_top_up_receipt_is_never_approved_without_a_person(self) -> None:
        for shop in (None, SHOP_A):
            await self.settings(shop, auto_approve_after_returning_only="0")
            buyer = await self.customer()
            await self.delivered_order(buyer, shop=shop)
            self.assertFalse(await self.process(await self.receipt(buyer, shop=shop, topup=True)), shop)


class InstantLimitTests(PolicyTestCase):
    async def test_a_clean_receipt_of_a_returning_customer_is_approved_at_once(self) -> None:
        await self.settings(SHOP_A)
        buyer = await self.customer()
        await self.delivered_order(buyer, shop=SHOP_A)
        self.assertTrue(await self.process(await self.receipt(buyer)))

    async def test_a_new_customer_waits_while_the_returning_rule_is_on(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_returning_only="1")
        buyer = await self.customer()
        self.assertFalse(await self.process(await self.receipt(buyer)))
        await self.settings(SHOP_A, auto_approve_after_returning_only="0")
        self.assertTrue(await self.process(await self.receipt(buyer)))

    async def test_history_in_another_shop_does_not_make_a_returning_customer(self) -> None:
        await self.settings(SHOP_A)
        buyer = await self.customer()
        await self.delivered_order(buyer, shop=SHOP_B)
        await self.delivered_order(buyer, shop=None)
        self.assertFalse(await self.process(await self.receipt(buyer)))

    async def test_the_amount_cap_applies_without_a_wait(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_max_amount=str(AMOUNT), auto_approve_after_returning_only="0")
        buyer = await self.customer()
        self.assertTrue(await self.process(await self.receipt(buyer, amount=AMOUNT)))
        self.assertFalse(await self.process(await self.receipt(buyer, amount=AMOUNT + 1)))

    async def test_a_shared_or_unknown_receipt_image_waits_for_a_person(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_returning_only="0")
        buyer = await self.customer()
        first = await self.receipt(buyer, image="same-photo")
        second = await self.receipt(buyer, image="same-photo")
        self.assertFalse(await self.process(first))
        self.assertFalse(await self.process(second))
        self.assertFalse(await self.process(await self.receipt(buyer, image=None)))

    async def test_a_blocked_customer_waits_for_a_person(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_returning_only="0")
        self.assertFalse(await self.process(await self.receipt(await self.customer(blocked=True))))

    async def test_another_shops_switch_does_not_approve_this_shops_receipt(self) -> None:
        await self.settings(SHOP_B, auto_approve_after_returning_only="0")
        buyer = await self.customer()
        self.assertFalse(await self.process(await self.receipt(buyer, shop=SHOP_A)))


class WaitModeTests(PolicyTestCase):
    async def test_a_renewal_at_once_still_obeys_the_cap_and_the_duplicate_rule(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_minutes="30", auto_approve_after_max_amount=str(AMOUNT))
        buyer = await self.customer()
        await self.delivered_order(buyer, shop=SHOP_A)
        self.assertTrue(await self.process(await self.receipt(buyer, note="renew:1")))
        self.assertFalse(await self.process(await self.receipt(buyer, note="renew:1", amount=AMOUNT + 1)))
        await self.receipt(buyer, note="renew:1", image="reused")
        self.assertFalse(await self.process(await self.receipt(buyer, note="renew:1", image="reused")))

    async def test_a_new_purchase_still_waits_for_the_schedule(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_minutes="30")
        buyer = await self.customer()
        await self.delivered_order(buyer, shop=SHOP_A)
        self.assertFalse(await self.process(await self.receipt(buyer)))


class RiskFailureTests(PolicyTestCase):
    async def test_a_failed_risk_check_is_labelled_for_review(self) -> None:
        buyer = await self.customer()
        payment_id = await self.receipt(buyer)
        failure = OperationalError("SELECT 1", {}, Exception("connection lost"))
        with patch.object(receipts, "assess_receipt", AsyncMock(side_effect=failure)):
            async with self.Session() as session:
                result = await receipts._assess_risk(
                    session, await session.get(Payment, payment_id), shop_id=SHOP_A, duplicates=0
                )
        self.assertTrue(result.needs_review)
        self.assertIn(risk.REASON_UNASSESSED, result.reasons)

    async def test_the_hold_keeps_a_receipt_whose_risk_was_not_assessed(self) -> None:
        await self.settings(SHOP_A, auto_approve_after_returning_only="0", **{risk.HOLD_KEY: "1"})
        buyer = await self.customer()
        unassessed = risk.ReceiptRisk(level=risk.LEVEL_REVIEW, reasons=(risk.REASON_UNASSESSED,))
        self.assertFalse(await self.process(await self.receipt(buyer), receipt_risk=unassessed))
        self.assertTrue(await self.process(await self.receipt(buyer), receipt_risk=risk.classify([])))


if __name__ == "__main__":
    unittest.main()
