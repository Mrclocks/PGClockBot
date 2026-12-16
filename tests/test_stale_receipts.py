"""Receipts whose order can no longer be paid leave every count and are closed for good.

Staff saw such receipts stay in «رسیدهای در انتظار بررسی» however often they opened and deleted
them: approving them could only be refused, so the count never went down, and they also counted
against the customer's limit of receipts under review.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, OrderStatus, Payment, PaymentStatus
from app.jobs import stale_receipts as sweep_job
from app.services import operator_queues as queues
from app.services.orders import approve_payment
from app.services.payment_limits import PENDING_REVIEW_LIMIT, assert_review_room
from app.services.stale_receipts import ORDER_CLOSED_TEXT, STALE_RECEIPT_NOTE, close_stale_receipts
from tests.postgres_support import add_rows, scoped_async_engine

CUSTOMER = 1
SHOP = 10
SHOP_CUSTOMER = 11

OPEN_RECEIPT = 600
DELIVERED_SIBLING = 601
CANCELLED_RENEWAL = 602
REJECTED_ORDER = 603
GATEWAY_ON_CANCELLED = 604
TOPUP = 605
SHOP_CANCELLED = 606
STALE = [DELIVERED_SIBLING, CANCELLED_RENEWAL, REJECTED_ORDER, SHOP_CANCELLED]


class StaleReceiptDb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER, telegram_id=101, referral_code="c", role="user"),
                BotUser(id=SHOP, telegram_id=110, referral_code="s", role="reseller"),
                BotUser(id=SHOP_CUSTOMER, telegram_id=111, referral_code="sc", role="user", reseller_id=SHOP),
                Order(id=500, user_id=CUSTOMER, amount=1000, status=OrderStatus.AWAITING_APPROVAL.value),
                Order(id=501, user_id=CUSTOMER, amount=1000, status=OrderStatus.DELIVERED.value),
                Order(id=502, user_id=CUSTOMER, amount=1000, status=OrderStatus.CANCELLED.value, note="renew:7"),
                Order(id=503, user_id=CUSTOMER, amount=1000, status=OrderStatus.REJECTED.value),
                Order(id=504, user_id=CUSTOMER, amount=1000, status=OrderStatus.CANCELLED.value),
                Order(id=505, user_id=SHOP_CUSTOMER, reseller_id=SHOP, amount=1000,
                      status=OrderStatus.CANCELLED.value),
                Payment(id=OPEN_RECEIPT, user_id=CUSTOMER, order_id=500, amount=1000, receipt_file_id="photoA"),
                Payment(id=611, user_id=CUSTOMER, order_id=501, amount=1000, receipt_file_id="photoP",
                        status=PaymentStatus.APPROVED.value),
                Payment(id=DELIVERED_SIBLING, user_id=CUSTOMER, order_id=501, amount=1000, receipt_file_id="photoB"),
                Payment(id=CANCELLED_RENEWAL, user_id=CUSTOMER, order_id=502, amount=1000, receipt_file_id="photoC"),
                Payment(id=REJECTED_ORDER, user_id=CUSTOMER, order_id=503, amount=1000, receipt_file_id="photoD"),
                Payment(id=GATEWAY_ON_CANCELLED, user_id=CUSTOMER, order_id=504, amount=1000,
                        receipt_file_id="psp:zarinpal:ref1"),
                Payment(id=TOPUP, user_id=CUSTOMER, amount=1000, receipt_file_id="photoE", is_wallet_topup=True),
                Payment(id=SHOP_CANCELLED, user_id=SHOP_CUSTOMER, order_id=505, amount=1000,
                        receipt_file_id="photoF"),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _statuses(self) -> dict[int, str]:
        async with self.Session() as session:
            rows = await session.execute(select(Payment.id, Payment.status))
            return {int(pid): status for pid, status in rows}


class CountTests(StaleReceiptDb):
    async def test_only_receipts_that_can_still_be_decided_are_counted_and_listed(self) -> None:
        async with self.Session() as session:
            total = await queues.count_pending_receipts(session, shop_id=None)
            listed = await queues.pending_receipts_page(session, shop_id=None, page=0)
            by_category = await queues.pending_receipt_category_counts(session, shop_id=None)
            renewals = await queues.count_pending_receipts(session, shop_id=None, category="renew")
            shop_total = await queues.count_pending_receipts(session, shop_id=SHOP)
        self.assertEqual(total, 2)
        self.assertEqual(sorted(p.id for p, _u in listed.items), [OPEN_RECEIPT, TOPUP])
        self.assertEqual(sum(by_category.values()), 2)
        self.assertEqual(renewals, 0)
        self.assertEqual(shop_total, 0)

    async def test_a_stale_receipt_cannot_be_opened_from_the_queue(self) -> None:
        async with self.Session() as session:
            self.assertIsNone(await queues.pending_receipt_in_queue(session, shop_id=None, payment_id=CANCELLED_RENEWAL))
            self.assertIsNotNone(await queues.pending_receipt_in_queue(session, shop_id=None, payment_id=OPEN_RECEIPT))

    async def test_stale_receipts_do_not_use_up_the_customers_review_limit(self) -> None:
        # Five pending photo receipts exist for the customer, but only two can still be decided.
        self.assertLess(2, PENDING_REVIEW_LIMIT)
        async with self.Session() as session:
            await assert_review_room(session, user_id=CUSTOMER, shop_id=None, payment_id=999)


class SweepTests(StaleReceiptDb):
    async def test_the_sweep_closes_stale_photo_receipts_once_and_leaves_the_rest(self) -> None:
        async with self.Session() as session:
            closed = await close_stale_receipts(session)
            again = await close_stale_receipts(session)
        self.assertEqual(closed, sorted(STALE))
        self.assertEqual(again, [])
        statuses = await self._statuses()
        for pid in STALE:
            self.assertEqual(statuses[pid], PaymentStatus.REJECTED.value)
        for pid in (OPEN_RECEIPT, TOPUP, GATEWAY_ON_CANCELLED):
            self.assertEqual(statuses[pid], PaymentStatus.PENDING.value)
        self.assertEqual(statuses[611], PaymentStatus.APPROVED.value)
        async with self.Session() as session:
            note = await session.scalar(select(Payment.review_note).where(Payment.id == CANCELLED_RENEWAL))
        self.assertEqual(note, STALE_RECEIPT_NOTE)

    async def test_a_receipt_whose_order_reopens_is_never_closed(self) -> None:
        async with self.Session() as session:
            order = await session.get(Order, 503)
            order.status = OrderStatus.AWAITING_RECEIPT.value
            await session.commit()
            closed = await close_stale_receipts(session)
        self.assertNotIn(REJECTED_ORDER, closed)
        self.assertEqual((await self._statuses())[REJECTED_ORDER], PaymentStatus.PENDING.value)

    async def test_the_batch_limit_is_kept(self) -> None:
        async with self.Session() as session:
            first = await close_stale_receipts(session, limit=2)
            rest = await close_stale_receipts(session, limit=2)
        self.assertEqual(first + rest, sorted(STALE))

    async def test_the_job_updates_every_staff_notice_even_when_one_edit_fails(self) -> None:
        sync = AsyncMock(side_effect=[RuntimeError("telegram down"), 1, 1, 1])
        with patch.object(sweep_job, "SessionLocal", self.Session), patch.object(sweep_job, "sync_review_messages", sync):
            await sweep_job.run_stale_receipt_sweep(bot=object())
        self.assertEqual([call.args[1] for call in sync.await_args_list], sorted(STALE))
        self.assertEqual((await self._statuses())[CANCELLED_RENEWAL], PaymentStatus.REJECTED.value)


class ApproveTests(StaleReceiptDb):
    async def test_approving_a_cancelled_orders_receipt_rejects_it_instead_of_approving(self) -> None:
        async with self.Session() as session:
            payment = await session.get(Payment, CANCELLED_RENEWAL)
            with self.assertRaises(ValueError) as caught:
                await approve_payment(session, payment, reviewer_tg=101)
        self.assertEqual(str(caught.exception), ORDER_CLOSED_TEXT)
        self.assertEqual((await self._statuses())[CANCELLED_RENEWAL], PaymentStatus.REJECTED.value)
        async with self.Session() as session:
            order = await session.get(Order, 502)
        self.assertEqual(order.status, OrderStatus.CANCELLED.value)

    async def test_approving_an_open_receipt_still_claims_the_order(self) -> None:
        async with self.Session() as session:
            payment = await session.get(Payment, OPEN_RECEIPT)
            with patch("app.services.orders.fulfill_paid_order", AsyncMock(return_value=None)) as fulfill:
                await approve_payment(session, payment, reviewer_tg=101)
        fulfill.assert_awaited_once()
        self.assertEqual((await self._statuses())[OPEN_RECEIPT], PaymentStatus.APPROVED.value)


if __name__ == "__main__":
    unittest.main()
