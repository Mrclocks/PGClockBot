"""The hub badge count and the list behind it read one queue definition, scoped to one shop."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    DeliveryFailure,
    Order,
    OrderStatus,
    Payment,
    ServiceCancellation,
    Ticket,
    UserService,
)
from app.services import operator_queues as queues
from app.services.admin_counters import pending_counts
from tests.postgres_support import add_rows, scoped_async_engine

PLATFORM_RECEIPTS = 25
PLATFORM_WAITING_TICKETS = 12
OLD_OPEN_CANCELLATION = 1
NEWER_CLOSED_CANCELLATIONS = 45


async def _all_pages(fetch) -> tuple[list, int]:
    """Walk every page the way the bot's «بعدی» button does; returns the items and the total."""
    first = await fetch(0)
    items = list(first.items)
    for page in range(1, first.pages):
        items.extend((await fetch(page)).items)
    return items, first.total


class OperatorQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        rows: list = [
            BotUser(id=1, telegram_id=101, referral_code="customer", role="user"),
            BotUser(id=2, telegram_id=102, referral_code="demo", role="user", is_demo=True),
            BotUser(id=10, telegram_id=110, referral_code="shop10", role="reseller"),
            BotUser(id=20, telegram_id=120, referral_code="shop20", role="reseller"),
            BotUser(id=11, telegram_id=111, referral_code="shopcust", role="user"),
            UserService(id=1, bot_user_id=1, pg_username="u1", pg_user_id=1),
            UserService(id=2, bot_user_id=11, pg_username="u2", pg_user_id=2),
        ]
        rows += [
            Payment(id=100 + n, user_id=1, amount=1000, receipt_file_id=f"r{n}", is_wallet_topup=True)
            for n in range(PLATFORM_RECEIPTS)
        ]
        rows += [
            Payment(id=200, user_id=2, amount=1000, receipt_file_id="demo", is_wallet_topup=True),
            Payment(id=201, user_id=1, amount=1000, receipt_file_id="done", is_wallet_topup=True, status="rejected"),
            Payment(id=202, user_id=1, amount=1000, receipt_file_id=None, is_wallet_topup=True),
            Order(id=300, user_id=11, reseller_id=10, amount=1000, status=OrderStatus.AWAITING_APPROVAL.value),
        ]
        rows.append(Payment(id=203, user_id=11, order_id=300, amount=1000, receipt_file_id="shop"))
        rows += [
            Ticket(id=400 + n, user_id=1, subject=f"t{n}", status="open") for n in range(PLATFORM_WAITING_TICKETS)
        ]
        rows += [
            Ticket(id=450, user_id=1, subject="answered", status="answered"),
            Ticket(id=451, user_id=1, subject="closed", status="closed"),
            Ticket(id=452, user_id=2, subject="demo", status="open"),
            Ticket(id=453, user_id=11, reseller_id=10, subject="shop", status="open"),
        ]
        rows.append(ServiceCancellation(
            id=OLD_OPEN_CANCELLATION, service_id=1, user_id=1, reason="old", pg_user_id=1, status="pending",
        ))
        rows += [
            ServiceCancellation(
                id=2 + n, service_id=1, user_id=1, reason="done", pg_user_id=1, status="rejected",
            )
            for n in range(NEWER_CLOSED_CANCELLATIONS)
        ]
        rows.append(ServiceCancellation(
            id=900, service_id=2, user_id=11, reseller_id=10, reason="shop", pg_user_id=2, status="review",
        ))
        rows += [
            Order(id=500, user_id=1, amount=1000, status=OrderStatus.PAID.value),
            Order(id=501, user_id=1, amount=1000, status=OrderStatus.DELIVERED.value, service_id=1),
            Order(id=502, user_id=1, amount=1000, status=OrderStatus.DELIVERING.value),
            Order(id=503, user_id=11, reseller_id=10, amount=1000, status=OrderStatus.PAID.value),
        ]
        rows += [
            DeliveryFailure(order_id=501, error="panel down", last_attempt_at=now),
            DeliveryFailure(order_id=502, error="timeout", last_attempt_at=now),
            DeliveryFailure(order_id=502, error="timeout again", last_attempt_at=now),
            DeliveryFailure(order_id=500, error="old", last_attempt_at=now, resolved_at=now),
        ]
        async with self.Session() as session:
            await add_rows(session, rows)
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_every_counted_receipt_is_reachable_from_the_list(self) -> None:
        async with self.Session() as session:
            badge = (await pending_counts(session, shop_id=None)).payments
            items, total = await _all_pages(
                lambda page: queues.pending_receipts_page(session, shop_id=None, page=page)
            )
        ids = [payment.id for payment, _user in items]
        self.assertEqual(badge, PLATFORM_RECEIPTS)
        self.assertEqual(total, badge)
        self.assertEqual(sorted(ids), [100 + n for n in range(PLATFORM_RECEIPTS)])

    async def test_demo_handled_and_receiptless_payments_are_neither_counted_nor_listed(self) -> None:
        async with self.Session() as session:
            items, _ = await _all_pages(lambda page: queues.pending_receipts_page(session, shop_id=None, page=page))
        ids = {payment.id for payment, _user in items}
        self.assertFalse(ids & {200, 201, 202, 203})

    async def test_a_forged_page_number_shows_the_last_page(self) -> None:
        async with self.Session() as session:
            result = await queues.pending_receipts_page(session, shop_id=None, page=9999)
        self.assertEqual((result.page, result.pages, len(result.items)), (2, 3, 5))
        self.assertFalse(result.has_next)

    async def test_ticket_badge_counts_exactly_the_waiting_list(self) -> None:
        async with self.Session() as session:
            badge = (await pending_counts(session, shop_id=None)).tickets
            waiting, total = await _all_pages(lambda page: queues.tickets_page(session, shop_id=None, page=page))
            answered, _ = await _all_pages(
                lambda page: queues.tickets_page(session, shop_id=None, page=page, answered=True)
            )
        self.assertEqual(badge, PLATFORM_WAITING_TICKETS)
        self.assertEqual(total, badge)
        self.assertEqual(sorted(t.id for t, _u in waiting), [400 + n for n in range(PLATFORM_WAITING_TICKETS)])
        self.assertEqual([t.id for t, _u in answered], [450])

    async def test_an_old_open_cancellation_behind_many_closed_ones_is_listed(self) -> None:
        async with self.Session() as session:
            badge = (await pending_counts(session, shop_id=None)).cancellations
            items, total = await _all_pages(
                lambda page: queues.open_cancellations_page(session, shop_id=None, page=page)
            )
        self.assertEqual((badge, total), (1, 1))
        self.assertEqual([(row.id, username) for row, username in items], [(OLD_OPEN_CANCELLATION, "u1")])

    async def test_delivery_badge_counts_each_order_of_the_list_once(self) -> None:
        async with self.Session() as session:
            badge = (await pending_counts(session, shop_id=None)).deliveries
            items, total = await _all_pages(lambda page: queues.delivery_queue_page(session, shop_id=None, page=page))
        self.assertEqual([order.id for order in items], [502, 501, 500])
        self.assertEqual((badge, total), (3, 3))

    async def test_a_shop_sees_only_its_own_queues(self) -> None:
        async with self.Session() as session:
            counts = await pending_counts(session, shop_id=10)
            other = await pending_counts(session, shop_id=20)
            receipts = await queues.pending_receipts_page(session, shop_id=10, page=0)
            tickets = await queues.tickets_page(session, shop_id=10, page=0)
            cancellations = await queues.open_cancellations_page(session, shop_id=10, page=0)
            deliveries = await queues.delivery_queue_page(session, shop_id=10, page=0)
            platform_receipt = await queues.pending_receipt_in_queue(session, shop_id=10, payment_id=100)
            own_receipt = await queues.pending_receipt_in_queue(session, shop_id=10, payment_id=203)
        self.assertEqual((counts.payments, counts.tickets, counts.cancellations, counts.deliveries), (1, 1, 1, 1))
        self.assertEqual(other.total, 0)
        self.assertEqual([p.id for p, _u in receipts.items], [203])
        self.assertEqual([t.id for t, _u in tickets.items], [453])
        self.assertEqual([c.id for c, _u in cancellations.items], [900])
        self.assertEqual([o.id for o in deliveries.items], [503])
        self.assertIsNone(platform_receipt)
        self.assertEqual(own_receipt[0].id, 203)

    async def test_a_reviewed_receipt_leaves_the_queue(self) -> None:
        async with self.Session() as session:
            payment = await session.get(Payment, 100)
            payment.status = "approved"
            await session.commit()
            found = await queues.pending_receipt_in_queue(session, shop_id=None, payment_id=100)
            badge = (await pending_counts(session, shop_id=None)).payments
        self.assertIsNone(found)
        self.assertEqual(badge, PLATFORM_RECEIPTS - 1)


if __name__ == "__main__":
    unittest.main()
