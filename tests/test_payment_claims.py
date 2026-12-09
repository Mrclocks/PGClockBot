"""A payment, an approval and a renewal are claimed once: a second or late call never charges or delivers again."""

from __future__ import annotations

from unittest.mock import AsyncMock

from sqlalchemy import func, select

from app.db.models import Order, Payment, Plan, UserService
from app.services.orders import apply_renewal, approve_payment, start_card_payment
from tests.test_paid_order_undelivered import UndeliveredPaidOrderTestCase

PANEL_USER = {"id": 9, "username": "u9", "subscription_url": "https://x/sub/t", "status": "active",
              "data_limit": 0, "expire": None, "used_traffic": 0}


class PaymentClaimCase(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg.create_user_from_template = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.modify_user_by_id = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.get_user_by_id = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.reset_user_by_id = AsyncMock()
        self.pg.modify_user_with_template = AsyncMock(return_value=dict(PANEL_USER))

    async def add_order(self, order_id: int, status: str, **extra: object) -> Order:
        self.session.add(Order(id=order_id, user_id=1, plan_id=1, amount=10, status=status, **extra))
        await self.session.commit()
        return await self.session.get(Order, order_id)

    async def payment_count(self, order_id: int) -> int:
        self.session.expire_all()
        return int(await self.session.scalar(
            select(func.count()).select_from(Payment).where(Payment.order_id == order_id)))


class StartPaymentTests(PaymentClaimCase):
    async def test_a_pending_order_is_claimed_once(self) -> None:
        order = await self.add_order(70, "pending")
        payment = await start_card_payment(self.session, order, 1)
        self.assertEqual((payment.order_id, payment.status), (70, "pending"))
        self.session.expire_all()
        self.assertEqual((await self.session.get(Order, 70)).status, "awaiting_receipt")

    async def test_an_order_past_checkout_cannot_be_claimed_again(self) -> None:
        for order_id, status in ((71, "paid"), (72, "delivered"), (73, "cancelled")):
            with self.subTest(status=status):
                order = await self.add_order(order_id, status)
                with self.assertRaises(ValueError):
                    await start_card_payment(self.session, order, 1)
                self.assertEqual(await self.payment_count(order_id), 0)
                self.session.expire_all()
                self.assertEqual((await self.session.get(Order, order_id)).status, status)

    async def test_a_stale_copy_of_a_paid_order_cannot_start_a_payment(self) -> None:
        stale = await self.add_order(74, "pending")
        async with self.session.bind.connect() as conn:  # another worker settles it meanwhile
            await conn.execute(Order.__table__.update().where(Order.id == 74).values(status="paid"))
            await conn.commit()
        with self.assertRaises(ValueError):
            await start_card_payment(self.session, stale, 1)
        self.assertEqual(await self.payment_count(74), 0)


class ApproveTwiceTests(PaymentClaimCase):
    async def approve(self, payment_id: int) -> Order | None:
        self.session.expire_all()
        return await approve_payment(self.session, await self.session.get(Payment, payment_id), reviewer_tg=0)

    async def test_a_second_approval_of_a_delivered_payment_delivers_nothing(self) -> None:
        await self.add_order(80, "awaiting_receipt")
        self.session.add(Payment(id=800, user_id=1, order_id=80, amount=10, status="pending", receipt_file_id="f"))
        await self.session.commit()
        delivered = await self.approve(800)
        self.assertEqual(delivered.status, "delivered")
        with self.assertRaises(ValueError):
            await self.approve(800)
        self.pg.create_user_from_template.assert_awaited_once()
        self.session.expire_all()
        self.assertEqual(await self.session.scalar(select(func.count()).select_from(UserService)), 1)


class RenewalClaimTests(PaymentClaimCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.session.add(UserService(id=5, bot_user_id=1, plan_id=1, pg_user_id=9, pg_username="u9"))
        await self.session.commit()

    def panel_writes(self) -> int:
        return self.pg.modify_user_by_id.await_count + self.pg.modify_user_with_template.await_count

    async def renew(self) -> Order:
        self.session.expire_all()
        order = await self.session.get(Order, 90)
        service = await self.session.get(UserService, 5)
        plan = await self.session.get(Plan, 1)
        return await apply_renewal(self.session, order, service, plan)

    async def test_a_renewal_runs_once_even_when_applied_twice(self) -> None:
        await self.add_order(90, "paid", note="renew:5", service_id=5)
        first = await self.renew()
        self.assertEqual(first.status, "delivered")
        calls = self.panel_writes()
        self.assertGreater(calls, 0)
        await self.renew()
        self.assertEqual(self.panel_writes(), calls)

    async def test_a_renewal_not_yet_paid_is_refused_without_touching_the_panel(self) -> None:
        await self.add_order(90, "pending", note="renew:5", service_id=5)
        with self.assertRaises(ValueError):
            await self.renew()
        self.assertEqual(self.panel_writes(), 0)
