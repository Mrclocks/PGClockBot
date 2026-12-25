"""Two requests or two operators acting on one order at the same moment.

An order is delivered once and paid once: money never goes back for a delivered order, a rejected
order is never delivered, and closing a leftover payment never changes a delivered order.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    BotUser,
    DeliveryFailure,
    DiscountCode,
    Order,
    Payment,
    PaymentSettlement,
    Plan,
    ServiceAddonPack,
    UserService,
)
from app.services import orders, table_bulk
from app.services.orders import WALLET_CHECKOUT_BUSY, pay_with_wallet, reject_payment, renew_service_with_plan, start_card_payment
from app.services.service_addons import create_addon_order
from tests.postgres_support import PostgresTestCase
from tests.test_renewal_preview import RenewalFixture, RenewalPG

BALANCE = 100_000
PRICE = 40_000
ORDER = 70
BUYER = 1
SHOP_OWNER = 2


class FakePanel:
    """Creates accounts after a short wait, or fails with ``error``."""

    def __init__(self) -> None:
        self.created: list[int] = []
        self.error: Exception | None = None
        self._ids = itertools.count(1)

    async def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.02)
        if self.error is not None:
            raise self.error
        user_id = next(self._ids)
        self.created.append(user_id)
        return {
            "id": user_id, "username": payload["username"], "status": "active", "group_ids": [1],
            "subscription_url": f"https://panel.test/sub/{user_id}abcdefgh",
        }

    async def delete_user_by_id(self, user_id: int) -> None:
        self.created.remove(user_id)


class OrderRaceTestCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakePanel()
        for target, value in (
            ("app.services.orders.get_pg", lambda: self.panel),
            ("app.services.orders._require_checkout_contact", AsyncMock()),
            ("app.services.orders.assert_method_open", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=BUYER, telegram_id=11, referral_code="buyer", role="user", wallet_balance=BALANCE),
                BotUser(id=SHOP_OWNER, telegram_id=12, referral_code="shop", role="reseller"),
                Plan(id=1, name="monthly", price=PRICE, data_limit_gb=10, duration_days=30, is_active=True, pg_group_ids="1"),
                DiscountCode(id=1, code="ONCE", percent=50, max_uses=1),
            ])
            await session.flush()
            session.add(Order(id=ORDER, user_id=BUYER, plan_id=1, amount=PRICE, status="pending"))
            await session.commit()

    async def pay(self, order_id: int = ORDER) -> Order:
        async with self.Session() as session:
            return await pay_with_wallet(
                session, await session.get(Order, order_id), await session.get(BotUser, BUYER)
            )

    async def fresh(self, model: type, row_id: int) -> Any:
        async with self.Session() as session:
            return await session.get(model, row_id)

    async def wallet(self) -> int:
        return int((await self.fresh(BotUser, BUYER)).wallet_balance)

    async def payment_statuses(self) -> list[str]:
        async with self.Session() as session:
            return list(await session.scalars(select(Payment.status).order_by(Payment.id)))

    async def count(self, column: Any) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count(column))) or 0)


class WalletCheckoutRaceTests(OrderRaceTestCase):
    async def pay_with_overtaking_request(self, other: Any) -> Any:
        """Pay while ``other`` runs between this request's debit and its delivery."""
        deliver = orders._resume_paid_wallet_order
        overtaken = False

        async def slow_first(*args: Any, **kwargs: Any) -> Order:
            nonlocal overtaken
            if not overtaken:
                overtaken = True
                await other()
            return await deliver(*args, **kwargs)

        with patch("app.services.orders._resume_paid_wallet_order", slow_first):
            return await self.pay()

    async def test_a_second_request_that_delivers_first_does_not_cause_a_refund(self) -> None:
        await self.pay_with_overtaking_request(self.pay)
        self.assertEqual((await self.fresh(Order, ORDER)).status, "delivered")
        self.assertEqual(await self.wallet(), BALANCE - PRICE)
        self.assertEqual(await self.payment_statuses(), ["approved"])
        self.assertEqual(len(self.panel.created), 1)

    async def test_an_order_another_request_is_delivering_is_not_refunded(self) -> None:
        async def start_delivery() -> None:
            async with self.Session() as session:
                (await session.get(Order, ORDER)).status = "delivering"
                await session.commit()

        with self.assertRaisesRegex(ValueError, WALLET_CHECKOUT_BUSY):
            await self.pay_with_overtaking_request(start_delivery)
        self.assertEqual((await self.fresh(Order, ORDER)).status, "delivering")
        self.assertEqual(await self.wallet(), BALANCE - PRICE)
        self.assertEqual(await self.payment_statuses(), ["approved"])
        self.assertEqual(await self.count(DeliveryFailure.id), 0)

    async def test_many_requests_at_once_charge_and_deliver_once(self) -> None:
        for round_no in range(1, 9):
            order_id = ORDER + round_no
            async with self.Session() as session:
                session.add(Order(id=order_id, user_id=BUYER, plan_id=1, amount=1_000, status="pending"))
                await session.commit()

            async def one(delay: float, target: int = order_id) -> Order:
                await asyncio.sleep(delay)
                return await self.pay(target)

            await asyncio.gather(*(one(n * 0.004) for n in range(5)), return_exceptions=True)
            self.assertEqual((await self.fresh(Order, order_id)).status, "delivered")
            self.assertEqual(await self.wallet(), BALANCE - 1_000 * round_no)
            self.assertEqual(await self.count(UserService.id), round_no)

    async def test_a_refused_delivery_still_returns_the_money_once(self) -> None:
        self.panel.error = httpx.ConnectError("panel is down")
        with self.assertRaises(httpx.ConnectError):
            await self.pay()
        self.assertEqual((await self.fresh(Order, ORDER)).status, "pending")
        self.assertEqual(await self.wallet(), BALANCE)
        self.assertEqual(await self.payment_statuses(), ["rejected"])
        self.panel.error = None
        await self.pay()
        self.assertEqual((await self.fresh(Order, ORDER)).status, "delivered")
        self.assertEqual(await self.wallet(), BALANCE - PRICE)

    async def test_a_failed_resume_keeps_the_money_and_lists_the_order(self) -> None:
        with patch("app.services.orders._resume_paid_wallet_order", side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await self.pay()
        self.panel.error = httpx.ConnectError("panel is down")
        with self.assertRaises(httpx.ConnectError):
            await self.pay()
        self.assertEqual((await self.fresh(Order, ORDER)).status, "paid")
        self.assertEqual(await self.wallet(), BALANCE - PRICE)
        self.assertEqual(await self.count(DeliveryFailure.id), 1)

    async def test_too_little_money_leaves_the_order_payable(self) -> None:
        async with self.Session() as session:
            (await session.get(BotUser, BUYER)).wallet_balance = 1
            await session.commit()
        with self.assertRaises(ValueError):
            await self.pay()
        self.assertEqual((await self.fresh(Order, ORDER)).status, "pending")
        self.assertEqual(await self.payment_statuses(), [])


class SlowServicePanel(RenewalPG):
    async def get_user_by_id(self, user_id: int) -> dict[str, Any]:
        await asyncio.sleep(0.02)
        return await super().get_user_by_id(user_id)


class ServiceChangeRaceTests(RenewalFixture):
    """Renewals and add-ons change a live service, so a refund there gives volume away."""

    async def pay_at_once(self, order_id: int) -> None:
        maker = async_sessionmaker(self.engine, expire_on_commit=False)

        async def one(delay: float) -> None:
            await asyncio.sleep(delay)
            async with maker() as session:
                await pay_with_wallet(session, await session.get(Order, order_id), await session.get(BotUser, 1))

        await asyncio.gather(*(one(n * 0.004) for n in range(5)), return_exceptions=True)

    async def assert_charged_and_applied_once(self, make_order: Any, *, rounds: int = 8) -> None:
        panel = SlowServicePanel()
        with patch("app.services.orders.get_pg", return_value=panel), patch(
            "app.services.pasarguard.get_pg", return_value=panel
        ):
            for round_no in range(1, rounds + 1):
                await self.session.execute(update(BotUser).where(BotUser.id == 1).values(wallet_balance=1_000))
                await self.session.commit()
                order = await make_order(await self.session.get(UserService, 1))
                await self.pay_at_once(int(order.id))
                await self.session.refresh(order)
                balance = await self.session.scalar(select(BotUser.wallet_balance).where(BotUser.id == 1))
                self.assertEqual((order.status, balance), ("delivered", 1_000 - order.amount))
                self.assertFalse(order.service_mutation_pending)
                self.assertEqual(len(panel.writes), round_no)

    async def test_a_renewal_paid_many_times_at_once(self) -> None:
        plan = await self.session.get(Plan, 1)
        await self.assert_charged_and_applied_once(
            lambda service: renew_service_with_plan(self.session, user_id=1, service=service, plan=plan)
        )

    async def test_an_addon_paid_many_times_at_once(self) -> None:
        pack = ServiceAddonPack(id=1, name="volume", kind="volume", amount=10, price=200, is_general=True)
        self.session.add(pack)
        await self.session.commit()
        await self.assert_charged_and_applied_once(
            lambda service: create_addon_order(self.session, user_id=1, service=service, pack=pack)
        )


class LeftoverPaymentTests(OrderRaceTestCase):
    async def start_card(self) -> int:
        async with self.Session() as session:
            order = await session.get(Order, ORDER)
            await orders.apply_discount_to_order(session, order, "ONCE")
            return int((await start_card_payment(session, order, BUYER)).id)

    async def test_paying_from_the_wallet_closes_the_open_card_payment(self) -> None:
        payment_id = await self.start_card()
        await self.pay()
        self.assertEqual((await self.fresh(Payment, payment_id)).status, "rejected")

    async def test_an_open_gateway_checkout_stays_open(self) -> None:
        payment_id = await self.start_card()
        async with self.Session() as session:
            session.add(PaymentSettlement(
                payment_id=payment_id, tenant_key=0, channel="psp", provider="mock", status="awaiting",
                amount=PRICE // 2, idempotency_key="psp:1", external_ref="ref",
            ))
            await session.commit()
        await self.pay()
        self.assertEqual((await self.fresh(Payment, payment_id)).status, "pending")

    async def test_rejecting_a_leftover_payment_leaves_the_delivered_order_alone(self) -> None:
        payment_id = await self.start_card()
        await self.pay()
        async with self.Session() as session:
            payment = await session.get(Payment, payment_id)
            payment.status = "pending"
            await session.commit()
            await reject_payment(session, payment, 0)
        order = await self.fresh(Order, ORDER)
        self.assertEqual((order.status, order.amount, order.discount_code), ("delivered", PRICE // 2, "ONCE"))
        self.assertEqual((await self.fresh(DiscountCode, 1)).used_count, 1)

    async def test_rejecting_the_only_payment_still_frees_the_code(self) -> None:
        payment_id = await self.start_card()
        async with self.Session() as session:
            await reject_payment(session, await session.get(Payment, payment_id), 0)
        order = await self.fresh(Order, ORDER)
        self.assertEqual((order.status, order.amount, order.discount_code), ("rejected", PRICE, None))
        self.assertEqual((await self.fresh(DiscountCode, 1)).used_count, 0)


class BulkApprovalRaceTests(OrderRaceTestCase):
    async def bulk_approve(self, *, reject_meanwhile: bool) -> tuple[int, int]:
        """Approve in bulk; another operator may reject right after the order was read."""
        async with self.Session() as session, self.Session() as other:
            read = session.get

            async def get(model: type, row_id: int, **options: Any) -> Any:
                row = await read(model, row_id, **options)
                if model is Order and reject_meanwhile and not other.info.get("rejected"):
                    other.info["rejected"] = True
                    await orders.reject_order(other, await other.get(Order, ORDER))
                return row

            with patch.object(session, "get", get), patch.object(table_bulk, "_notify_bulk_approved", AsyncMock()):
                return await table_bulk.bulk_order_action(session, {"role": "admin"}, [ORDER], "approve")

    async def set_status(self, status: str) -> None:
        async with self.Session() as session:
            (await session.get(Order, ORDER)).status = status
            await session.commit()

    async def test_an_order_rejected_meanwhile_is_not_delivered(self) -> None:
        for status in ("awaiting_approval", "awaiting_receipt", "pending"):
            with self.subTest(status=status):
                await self.set_status(status)
                self.assertEqual(await self.bulk_approve(reject_meanwhile=True), (0, 1))
                self.assertEqual((await self.fresh(Order, ORDER)).status, "rejected")
                self.assertEqual(self.panel.created, [])

    async def test_a_waiting_order_is_still_approved_and_delivered(self) -> None:
        await self.set_status("awaiting_approval")
        self.assertEqual(await self.bulk_approve(reject_meanwhile=False), (1, 0))
        self.assertEqual((await self.fresh(Order, ORDER)).status, "delivered")
        self.assertEqual(len(self.panel.created), 1)
