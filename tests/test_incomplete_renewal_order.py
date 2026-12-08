"""A renewal order without a target service is refused instead of renewing nothing or falling through."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, OrderStatus, Plan
from app.services.orders import fulfill_paid_order, manual_fulfill_unpaid_order
from tests.postgres_support import scoped_async_engine


class IncompleteRenewalOrderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(BotUser(id=1, telegram_id=11, referral_code="buyer", role="user"))
        self.session.add(Plan(id=1, name="monthly", price=10, is_active=True))
        await self.session.commit()
        self.renewal = AsyncMock()
        self.delivery = AsyncMock()
        self.patches = [
            patch("app.services.orders.apply_renewal", self.renewal),
            patch("app.services.orders.deliver_order", self.delivery),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        await self.session.close()
        await self.engine.dispose()

    async def renewal_order(self, status: str) -> Order:
        order = Order(user_id=1, plan_id=1, amount=10, status=status, note="renew:5", service_id=None)
        self.session.add(order)
        await self.session.commit()
        return order

    def assert_nothing_delivered(self) -> None:
        self.renewal.assert_not_awaited()
        self.delivery.assert_not_awaited()

    async def test_a_paid_renewal_without_a_service_is_refused(self) -> None:
        order = await self.renewal_order(OrderStatus.PAID.value)
        with self.assertRaises(ValueError):
            await fulfill_paid_order(self.session, order)
        self.assert_nothing_delivered()

    async def test_a_manual_approval_of_a_renewal_without_a_service_is_refused(self) -> None:
        order = await self.renewal_order(OrderStatus.PENDING.value)
        with self.assertRaises(ValueError):
            await manual_fulfill_unpaid_order(self.session, order)
        self.assert_nothing_delivered()


if __name__ == "__main__":
    unittest.main()
