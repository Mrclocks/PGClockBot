"""A free add-on whose delivery fails is undone, so the customer can try again and nothing stays half applied."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentStatus, ServiceAddonPack, UserService
from tests.postgres_support import add_rows
from tests.test_shop_entry import CUSTOMER_TELEGRAM_ID, ShopEntryCase

SERVICE_ID = 70
PACK_ID = 71


class FreeAddonFailureTests(ShopEntryCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            customer = await session.scalar(select(BotUser).where(BotUser.telegram_id == CUSTOMER_TELEGRAM_ID))
            await add_rows(session, [
                UserService(id=SERVICE_ID, bot_user_id=customer.id, plan_id=11, pg_user_id=9, pg_username="u9"),
                ServiceAddonPack(id=PACK_ID, name="gift 5GB", kind="volume", amount=5, price=0,
                                 is_general=True, is_active=True),
            ])
            await session.commit()
        self.apply = AsyncMock(side_effect=RuntimeError("panel timeout"))
        patcher = patch("app.services.service_addons.apply_service_addon", self.apply)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def addon_order(self) -> tuple[Order, list[Payment]]:
        async with self.sim.Session() as session:
            order = await session.scalar(select(Order).where(Order.service_id == SERVICE_ID))
            payments = list(await session.scalars(select(Payment).where(Payment.order_id == order.id)))
            return order, payments

    async def test_a_failed_free_add_on_is_reopened_and_its_claim_released(self) -> None:
        await self.sim._tap(self.latest(), f"svc:addonpay:{SERVICE_ID}:{PACK_ID}")
        self.apply.assert_awaited_once()
        order, payments = await self.addon_order()
        self.assertEqual(order.status, OrderStatus.PENDING.value)
        self.assertNotIn(PaymentStatus.APPROVED.value, [payment.status for payment in payments])
        self.assertIn("❌", self.latest().text)
