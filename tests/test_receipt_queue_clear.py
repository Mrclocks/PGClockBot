"""Staff clear the receipt queue in one go: per shop, only old receipts, each rejected and notified once."""

from __future__ import annotations

import asyncio
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import func, select

from app.db.models import OrderStatus, Payment, PaymentSettlement, PaymentStatus
from app.services import receipt_queue_clear as clearing
from app.services.customer_action_notices import notice_text
from app.services.receipt_clear_texts import REJECTED_ACTION
from tests.test_receipt_queue_scope import (
    CUSTOMER,
    NOW,
    SHOP_A,
    SHOP_A_CUSTOMER,
    SHOP_B,
    SHOP_B_CUSTOMER,
    ReceiptQueueCase,
)


class ClearCase(ReceiptQueueCase):
    async def clear(self, shop: int | None, days: int | None, *, notify: bool = True) -> clearing.ClearResult:
        async with self.Session() as session:
            return await clearing.clear_receipts(
                session, shop_id=shop, days=days, reviewer_tg=999, notify=notify, now=NOW,
            )


class ClearTests(ClearCase):
    async def test_clear_rejects_old_receipts_and_queues_one_notice_each(self) -> None:
        old_order = await self.receipt(days_old=10)
        old_topup = await self.receipt(days_old=8, order_status=None)
        fresh = await self.receipt(days_old=0)

        async with self.Session() as session:
            preview = await clearing.preview_clear(session, shop_id=None, days=7, now=NOW)
        self.assertEqual((preview.count, preview.amount), (2, 2000))

        result = await self.clear(None, 7)

        self.assertEqual(sorted(result.rejected_ids), sorted([old_order, old_topup]))
        self.assertEqual((result.skipped, result.remaining), (0, 0))
        self.assertEqual(await self.payment_status(old_order), PaymentStatus.REJECTED.value)
        self.assertEqual(await self.order_status_of(old_order), OrderStatus.REJECTED.value)
        self.assertEqual(await self.payment_status(old_topup), PaymentStatus.REJECTED.value)
        self.assertEqual(await self.payment_status(fresh), PaymentStatus.PENDING.value)
        notices = await self.notices()
        self.assertEqual(sorted(n.service_name for n in notices), sorted([f"#{old_order}", f"#{old_topup}"]))
        self.assertTrue(all(n.action == REJECTED_ACTION and n.telegram_id == 5000 for n in notices))
        self.assertEqual(await self.queue_count(None), 1)

    async def test_silent_clear_sends_no_notice(self) -> None:
        payment_id = await self.receipt()
        result = await self.clear(None, None, notify=False)
        self.assertEqual(result.rejected_ids, [payment_id])
        self.assertEqual(await self.notices(), [])

    async def test_clear_of_one_shop_leaves_other_shops_and_the_platform_alone(self) -> None:
        shop_a_order = await self.receipt(shop=SHOP_A, user=SHOP_A_CUSTOMER)
        shop_a_topup = await self.receipt(shop=SHOP_A, user=SHOP_A_CUSTOMER, order_status=None)
        shop_b = await self.receipt(shop=SHOP_B, user=SHOP_B_CUSTOMER)
        shop_b_topup = await self.receipt(shop=SHOP_B, user=SHOP_B_CUSTOMER, order_status=None)
        platform = await self.receipt()

        result = await self.clear(SHOP_A, None)

        self.assertEqual(sorted(result.rejected_ids), sorted([shop_a_order, shop_a_topup]))
        for untouched in (shop_b, shop_b_topup, platform):
            self.assertEqual(await self.payment_status(untouched), PaymentStatus.PENDING.value)
        self.assertEqual({n.shop_id for n in await self.notices()}, {SHOP_A})

    async def test_repeated_clear_does_not_reject_or_notify_twice(self) -> None:
        await self.receipt()
        first = await self.clear(None, None)
        second = await self.clear(None, None)
        self.assertEqual((first.rejected, second.rejected), (1, 0))
        self.assertEqual(len(await self.notices()), 1)

    async def test_concurrent_clears_reject_each_receipt_once(self) -> None:
        for _ in range(6):
            await self.receipt()
        results = await asyncio.gather(self.clear(None, None), self.clear(None, None))
        self.assertEqual(sum(r.rejected for r in results), 6)
        rejected = [pid for r in results for pid in r.rejected_ids]
        self.assertEqual(len(rejected), len(set(rejected)))
        self.assertEqual(len(await self.notices()), 6)

    async def test_receipt_with_an_open_gateway_checkout_is_kept(self) -> None:
        payment_id = await self.receipt()
        async with self.Session() as session:
            session.add(PaymentSettlement(
                payment_id=payment_id, channel="card_auto", provider="bank", status="awaiting",
                amount=1000, currency="IRT", idempotency_key="k1",
            ))
            await session.commit()
        result = await self.clear(None, None)
        self.assertEqual(result.rejected, 0)
        self.assertEqual(await self.payment_status(payment_id), PaymentStatus.PENDING.value)

    async def test_receipt_decided_after_listing_is_not_rejected_or_notified(self) -> None:
        payment_id = await self.receipt()
        clause = clearing._clearable(None, None, NOW)
        async with self.Session() as session:
            await session.execute(
                Payment.__table__.update().where(Payment.id == payment_id).values(status=PaymentStatus.APPROVED.value)
            )
            await session.commit()
            rejected = await clearing._reject_one(
                session, payment_id, 5000, shop_id=None, clause=clause, reviewer_tg=999, notify=True,
            )
        self.assertFalse(rejected)
        self.assertEqual(await self.payment_status(payment_id), PaymentStatus.APPROVED.value)
        self.assertEqual(await self.notices(), [])

    async def test_one_run_is_bounded_and_reports_what_remains(self) -> None:
        async with self.Session() as session:
            session.add_all([
                Payment(user_id=CUSTOMER, amount=1, receipt_file_id=f"f{n}", is_wallet_topup=True,
                        receipt_at=NOW - timedelta(days=2))
                for n in range(clearing.CLEAR_BATCH + 3)
            ])
            await session.commit()
        result = await self.clear(None, None, notify=False)
        self.assertEqual((result.rejected, result.remaining), (clearing.CLEAR_BATCH, 3))
        async with self.Session() as session:
            pending = await session.scalar(
                select(func.count()).select_from(Payment).where(Payment.status == PaymentStatus.PENDING.value)
            )
        self.assertEqual(pending, 3)


class ClearRulesTests(unittest.TestCase):
    def test_only_offered_ages_are_accepted(self) -> None:
        self.assertEqual(clearing.parse_age("7"), 7)
        self.assertIsNone(clearing.parse_age("all"))
        for forged in ("0", "-1", "365", "", "7 ", "true"):
            with self.assertRaises(ValueError):
                clearing.parse_age(forged)

    def test_customer_notice_escapes_the_reference(self) -> None:
        text = notice_text(REJECTED_ACTION, service_name="<b>#5</b>", reason="")
        self.assertIn("&lt;b&gt;#5&lt;/b&gt;", text)
        self.assertNotIn("<b>#5</b>", text)


class ClearHandlerTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, data: str) -> MagicMock:
        callback = MagicMock()
        callback.data = data
        callback.answer = AsyncMock()
        callback.message = MagicMock()
        return callback

    async def test_actor_without_access_cannot_run_a_clear(self) -> None:
        from app.bot.handlers import receipt_queue_clear as handler
        from app.services import bot_feedback_texts as feedback

        callback = self.callback("oq:p:rx:all:s")
        with patch.object(handler, "resolve_scope", AsyncMock(return_value=None)), \
                patch.object(handler.clearing, "clear_receipts", AsyncMock()) as clear:
            await handler.receipt_queue_clear(callback, MagicMock(), MagicMock())
        clear.assert_not_called()
        callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)

    async def test_run_uses_the_shop_resolved_from_the_actor(self) -> None:
        from app.bot.handlers import receipt_queue_clear as handler
        from app.bot.handlers.queue_lists import shop_scope

        callback = self.callback("oq:s:rx:30:n")
        user = MagicMock(id=1, telegram_id=4242)
        result = clearing.ClearResult(rejected_ids=[3], skipped=0, remaining=0)
        with patch.object(handler, "resolve_scope", AsyncMock(return_value=shop_scope(SHOP_A))), \
                patch.object(handler.clearing, "clear_receipts", AsyncMock(return_value=result)) as clear, \
                patch.object(handler.clearing, "sync_cleared_cards", AsyncMock()), \
                patch.object(handler, "safe_edit_text", AsyncMock()):
            await handler.receipt_queue_clear(callback, MagicMock(), user)
        clear.assert_awaited_once()
        kwargs = clear.await_args.kwargs
        self.assertEqual((kwargs["shop_id"], kwargs["days"], kwargs["notify"], kwargs["reviewer_tg"]),
                         (SHOP_A, 30, True, 4242))


if __name__ == "__main__":
    unittest.main()
