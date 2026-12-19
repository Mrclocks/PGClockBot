"""The receipt queue counts receipt photos only: an unpaid online checkout is not a receipt to review."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    CustomerNotice,
    Order,
    OrderStatus,
    Payment,
)
from app.services import operator_queues as queues
from app.services.shop_scope import pending_receipt_clause
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 81, 82
CUSTOMER, SHOP_A_CUSTOMER, SHOP_B_CUSTOMER = 500, 501, 502
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


class ReceiptQueueCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            for shop in (SHOP_A, SHOP_B):
                session.add(BotUser(id=shop, telegram_id=shop * 10, referral_code=f"s{shop}", role="reseller"))
            session.add(BotUser(id=CUSTOMER, telegram_id=5000, referral_code="c500"))
            session.add(BotUser(id=SHOP_A_CUSTOMER, telegram_id=5010, referral_code="c501", reseller_id=SHOP_A))
            session.add(BotUser(id=SHOP_B_CUSTOMER, telegram_id=5020, referral_code="c502", reseller_id=SHOP_B))
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def receipt(
        self, *, shop: int | None = None, user: int = CUSTOMER, days_old: int = 10,
        order_status: str | None = OrderStatus.AWAITING_APPROVAL.value, file_id: str = "AgACAgQAAxkBAAI",
    ) -> int:
        """A pending payment with a receipt; ``order_status=None`` makes it a wallet top-up."""
        async with self.Session() as session:
            order_id = None
            if order_status is not None:
                order = Order(user_id=user, amount=1000, status=order_status, reseller_id=shop)
                session.add(order)
                await session.flush()
                order_id = int(order.id)
            payment = Payment(
                user_id=user, amount=1000, order_id=order_id, receipt_file_id=file_id,
                receipt_at=NOW - timedelta(days=days_old), is_wallet_topup=order_status is None,
                wallet_shop_id=shop if order_status is None else None,
            )
            session.add(payment)
            await session.commit()
            return int(payment.id)

    async def payment_status(self, payment_id: int) -> str:
        async with self.Session() as session:
            return await session.scalar(select(Payment.status).where(Payment.id == payment_id))

    async def order_status_of(self, payment_id: int) -> str:
        async with self.Session() as session:
            return await session.scalar(
                select(Order.status).join(Payment, Payment.order_id == Order.id).where(Payment.id == payment_id)
            )

    async def notices(self) -> list[CustomerNotice]:
        async with self.Session() as session:
            return list((await session.scalars(select(CustomerNotice).order_by(CustomerNotice.id))).all())

    async def queue_count(self, shop: int | None) -> int:
        async with self.Session() as session:
            return await queues.count_pending_receipts(session, shop_id=shop)


class QueueCountTests(ReceiptQueueCase):
    async def test_queue_counts_receipt_photos_not_gateway_records(self) -> None:
        photo_topup = await self.receipt(order_status=None)
        photo_order = await self.receipt()
        await self.receipt(file_id="psp:zarinpal:A123")  # online checkout opened, never paid
        await self.receipt(file_id="card_auto:awaiting:7")
        await self.receipt(order_status=None, file_id="psp:sunpay:B9")
        await self.receipt(order_status=OrderStatus.CANCELLED.value)

        self.assertEqual(await self.queue_count(None), 2)
        async with self.Session() as session:
            page = await queues.pending_receipts_page(session, shop_id=None, page=0)
            listed = {int(payment.id) for payment, _ in page.items}
            categories = await queues.pending_receipt_category_counts(session, shop_id=None)
        self.assertEqual(listed, {photo_topup, photo_order})
        self.assertEqual(sum(categories.values()), 2)

    async def test_a_gateway_record_cannot_be_opened_from_the_receipt_queue(self) -> None:
        gateway = await self.receipt(file_id="psp:zarinpal:A123")
        async with self.Session() as session:
            self.assertIsNone(await queues.pending_receipt_in_queue(session, shop_id=None, payment_id=gateway))

    async def test_dashboards_and_review_cap_use_the_same_definition_per_shop(self) -> None:
        await self.receipt(shop=SHOP_A, user=SHOP_A_CUSTOMER)
        await self.receipt(shop=SHOP_A, user=SHOP_A_CUSTOMER, file_id="psp:zarinpal:Z1")
        await self.receipt(shop=SHOP_B, user=SHOP_B_CUSTOMER)
        async with self.Session() as session:
            counts = {
                shop: await session.scalar(
                    select(func.count()).select_from(Payment)
                    .outerjoin(Order, Order.id == Payment.order_id)
                    .where(pending_receipt_clause(shop))
                )
                for shop in (None, SHOP_A, SHOP_B)
            }
        self.assertEqual(counts, {None: 0, SHOP_A: 1, SHOP_B: 1})


if __name__ == "__main__":
    unittest.main()
