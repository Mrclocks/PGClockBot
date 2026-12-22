"""A cancellation whose approval stopped halfway comes back to the operator's queue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.db.models import ServiceCancellation, ShopWallet
from app.services.operator_queues import count_open_cancellations
from app.services.service_cancellations import approve_cancellation, pending_cancellation_count
from tests.test_cancellation_review_bot import ReviewCase


class InterruptedCancellationTests(ReviewCase):
    async def processing(self, lock: timedelta) -> None:
        """The shop's request as an approval left it, its lock ending ``lock`` from now."""
        await self.session.execute(
            update(ServiceCancellation).where(ServiceCancellation.id == self.shop_request).values(
                status="processing", refund_amount=300, lock_token="t",
                locked_until=datetime.now(timezone.utc) + lock,
            ).execution_options(synchronize_session=False)
        )
        await self.session.commit()
        self.session.expire_all()

    async def counts(self, shop_id: int | None) -> tuple[int, int]:
        return (await count_open_cancellations(self.session, shop_id=shop_id),
                await pending_cancellation_count(self.session, shop_id))

    async def test_only_an_expired_approval_waits_for_the_operator_of_its_own_shop(self) -> None:
        await self.processing(timedelta(minutes=5))
        self.assertEqual(await self.counts(2), (0, 0), "somebody is working on it")
        await self.processing(timedelta(minutes=-1))
        self.assertEqual(await self.counts(2), (1, 1))
        self.assertEqual(await self.counts(3), (0, 0))
        self.assertEqual(await self.counts(None), (1, 1), "the platform still has only its own request")

    async def test_the_operator_finishes_it_once(self) -> None:
        await self.processing(timedelta(minutes=-1))
        for _ in range(2):
            await approve_cancellation(self.session, self.shop_request, shop_id=2, actor="op", amount=300, note="")
        self.assertEqual(await self.session.scalar(select(ShopWallet.balance).where(ShopWallet.user_id == 4)), 300)
        self.assertEqual(await self.counts(2), (0, 0))
