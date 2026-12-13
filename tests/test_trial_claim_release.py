"""An unpaid trial order that is cancelled, rejected or cleaned up gives the customer their trial back."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, OrderStatus, Payment, PaymentStatus, TrialClaim
from app.services.order_purge import ORDER, run_purge
from app.services.orders import cancel_order, reject_order, reject_payment
from tests.postgres_support import scoped_async_engine

PENDING = OrderStatus.PENDING.value


class TrialClaimReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(BotUser(id=1, telegram_id=11, referral_code="buyer", role="user"))
        await self.session.flush()
        self.order = Order(id=20, user_id=1, amount=0, status=PENDING)
        self.session.add(self.order)
        await self.session.flush()
        self.session.add(TrialClaim(user_id=1, shop_key="platform", order_id=20, telegram_id=11))
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def claims(self) -> int:
        self.session.expire_all()
        return int(await self.session.scalar(select(func.count()).select_from(TrialClaim)))

    async def test_cancelling_the_order_releases_the_trial(self) -> None:
        await cancel_order(self.session, self.order, note="customer cancelled")
        self.assertEqual(await self.claims(), 0)

    async def test_rejecting_the_order_releases_the_trial(self) -> None:
        await reject_order(self.session, self.order, note="staff rejected")
        self.assertEqual(await self.claims(), 0)

    async def test_rejecting_its_payment_releases_the_trial(self) -> None:
        payment = Payment(user_id=1, order_id=20, amount=0, method="card", status=PaymentStatus.PENDING.value)
        self.session.add(payment)
        await self.session.commit()
        await reject_payment(self.session, payment, reviewer_tg=0, note="no receipt")
        self.assertEqual(await self.claims(), 0)

    async def test_cleaning_up_the_old_order_releases_the_trial(self) -> None:
        later = datetime.now(timezone.utc) + timedelta(days=30)
        counts = await run_purge(self.session, shop_id=None, tags=frozenset({f"{ORDER}:{PENDING}"}), days=1, now=later)
        self.assertEqual(counts.orders, 1)
        self.assertEqual(await self.claims(), 0)


if __name__ == "__main__":
    unittest.main()
