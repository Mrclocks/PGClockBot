"""A delegated receipt always reaches staff: interrupted calls, automatic rejections and a busy verifier."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from app.bot.handlers import shop as shop_handlers
from app.db.models import Payment
from app.services import notifications, receipts
from app.services import receipt_verifier as verifier
from app.services.approval_rule import ApprovalLimits
from app.services.orders import start_card_payment
from app.services.verifier_handoff import HANDOFF_AFTER, hand_over_unfinished, unfinished_reviews
from tests.postgres_support import scoped_sync_engine
from tests.test_payment_claims import PaymentClaimCase
from tests.test_scheduled_approval import NOW, ApprovalTestCase

CARD = "1234567890123456"
ENV = {"RECEIPT_VERIFIER_MAIN_URL": "https://example.invalid/review", "RECEIPT_VERIFIER_MAIN_TOKEN": "x" * 40}


def telegram_bot() -> AsyncMock:
    bot = AsyncMock()
    bot.id = 5
    bot.get_file.return_value.file_path = "fake.jpg"
    bot.download_file.side_effect = lambda _path: io.BytesIO(b"photo")
    return bot


def after_deadline() -> datetime:
    return datetime.now(timezone.utc) + HANDOFF_AFTER + timedelta(seconds=5)


@patch.dict(os.environ, ENV)
class SubmittedReceiptTests(PaymentClaimCase):
    async def _payment(self) -> Payment:
        order = await self.add_order(73, "pending")
        return await start_card_payment(self.session, order, 1, destination=CARD)

    async def _sweep(self, bot: AsyncMock, now: datetime) -> int:
        return await hand_over_unfinished(self.session, open_bot=AsyncMock(return_value=(bot, False)), now=now)

    async def _interrupt(self, payment: Payment, bot: AsyncMock) -> None:
        started = asyncio.Event()

        async def hang(*_args: object) -> str:
            started.set()
            await asyncio.Event().wait()
            return "approve"

        with patch.object(verifier, "request_verdict", hang):
            call = asyncio.create_task(receipts.submit_receipt(
                self.session, payment, bot=bot, file_id="photo", file_unique_id="unique",
            ))
            await asyncio.wait_for(started.wait(), 10)
            call.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await call
        await self.session.rollback()

    async def test_an_interrupted_call_is_handed_to_staff_exactly_once(self) -> None:
        payment, bot = await self._payment(), telegram_bot()
        with (
            patch.object(receipts, "notify_pending_approval", AsyncMock()) as staff,
            patch.object(receipts, "report_new_order", AsyncMock()),
        ):
            await self._interrupt(payment, bot)
            staff.assert_not_awaited()
            self.assertEqual(await self._sweep(bot, datetime.now(timezone.utc)), 0)
            self.assertEqual(await self._sweep(bot, after_deadline()), 1)
            self.assertEqual(await self._sweep(bot, after_deadline()), 0)
            staff.assert_awaited_once()
        self.assertFalse(verifier._running_calls)

    async def test_a_receipt_staff_already_have_is_not_sent_again(self) -> None:
        payment, bot = await self._payment(), telegram_bot()
        with (
            patch.object(verifier, "request_verdict", AsyncMock(return_value="review")),
            patch.object(receipts, "notify_pending_approval", AsyncMock()) as staff,
            patch.object(receipts, "report_new_order", AsyncMock()),
        ):
            await receipts.submit_receipt(self.session, payment, bot=bot, file_id="photo", file_unique_id="unique")
            self.assertEqual(await self._sweep(bot, after_deadline()), 0)
            staff.assert_awaited_once()

    async def test_an_approval_that_fails_asks_staff_once(self) -> None:
        payment, bot = await self._payment(), telegram_bot()
        with (
            patch.object(verifier, "request_verdict", AsyncMock(return_value="approve")),
            patch.object(receipts, "_passes_safeguards", AsyncMock(return_value=True)),
            patch.object(receipts, "approve_payment", AsyncMock(side_effect=ValueError("no"))),
            patch.object(receipts, "notify_pending_approval", AsyncMock()) as staff,
        ):
            await receipts.submit_receipt(self.session, payment, bot=bot, file_id="photo", file_unique_id="unique")
            self.assertEqual(await self._sweep(bot, after_deadline()), 0)
            staff.assert_awaited_once()

    async def test_a_rejection_tells_staff_and_the_customer_once(self) -> None:
        payment, bot = await self._payment(), telegram_bot()
        with (
            patch.object(verifier, "request_verdict", AsyncMock(return_value="reject")),
            patch.object(notifications, "_dispatch_dual_notify", AsyncMock(return_value=1)) as staff,
        ):
            answer = await receipts.submit_receipt(
                self.session, payment, bot=bot, file_id="photo", file_unique_id="unique",
            )
        self.assertIsNone(answer)
        staff.assert_awaited_once()
        self.assertIn("رد خودکار", staff.await_args.args[3])
        bot.send_message.assert_awaited_once()
        self.assertIn("پرداخت رد شد", bot.send_message.await_args.args[1])
        self.assertIsNotNone(bot.send_message.await_args.kwargs["reply_markup"])
        await self.session.refresh(payment)
        self.assertEqual(payment.status, "rejected")


class SweepTests(ApprovalTestCase):
    async def _delegated(self, session, **values: object) -> Payment:
        payment = await self._receipt(session, **values)
        payment.verifier_destination = "encrypted"
        return payment

    async def test_only_undecided_delegated_receipts_past_the_deadline_are_found_with_their_shop(self) -> None:
        async with self.Session() as session:
            main = await self._delegated(session, minutes_ago=10)
            shop = await self._delegated(session, minutes_ago=9, shop=self.shop_a.id)
            replaced = await self._delegated(session, minutes_ago=8)
            replaced.verifier_handoff_at = NOW - timedelta(days=2)
            await self._delegated(session, minutes_ago=1)
            await self._delegated(session, status="approved")
            await self._delegated(session, order_status="cancelled")
            (await self._delegated(session)).verifier_handoff_at = NOW
            await self._receipt(session)
            await session.commit()
            self.assertEqual(
                await unfinished_reviews(session, now=NOW),
                [(main.id, None), (shop.id, self.shop_a.id), (replaced.id, None)],
            )

    async def test_each_receipt_goes_through_its_own_shops_bot_and_one_failure_does_not_stop_the_rest(self) -> None:
        async with self.Session() as session:
            broken = await self._delegated(session, minutes_ago=10, shop=self.shop_a.id)
            good = await self._delegated(session, minutes_ago=9, shop=self.shop_b.id)
            await session.commit()
            bots = {self.shop_a.id: telegram_bot(), self.shop_b.id: telegram_bot()}

            async def open_bot(shop_id: int | None) -> tuple[AsyncMock, bool]:
                return bots[shop_id], False

            async def notify(_bot: object, _session: object, payment: Payment, *_args: object, **_kw: object) -> None:
                if payment.id == broken.id:
                    raise RuntimeError("telegram")

            with (
                patch.object(receipts, "notify_pending_approval", AsyncMock(side_effect=notify)) as staff,
                patch.object(receipts, "report_new_order", AsyncMock()),
            ):
                self.assertEqual(await hand_over_unfinished(session, open_bot=open_bot, now=NOW), 1)
            sent = {call.args[2].id: call.args[0] for call in staff.await_args_list}
            self.assertEqual(sent, {broken.id: bots[self.shop_a.id], good.id: bots[self.shop_b.id]})

    async def test_two_workers_cannot_both_claim_a_receipt(self) -> None:
        async with self.Session() as session:
            payment = await self._delegated(session)
            await session.commit()

        async def claim() -> bool:
            async with self.Session() as own:
                return await verifier.claim_handoff(own, payment.id)

        self.assertEqual(sorted(await asyncio.gather(claim(), claim())), [False, True])


class BusyVerifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_calls_beyond_the_shops_limit_go_to_staff_without_waiting(self) -> None:
        endpoint = verifier.Endpoint("https://example.invalid", "x" * 40)
        release = asyncio.Event()

        async def slow(_client: httpx.AsyncClient, _endpoint: object, _payload: object) -> str:
            await release.wait()
            return "approve"

        def call(shop_id: int | None) -> asyncio.Task[str]:
            evidence = verifier.Evidence(shop_id, b"photo", False, None, ApprovalLimits(0, False))
            return asyncio.create_task(verifier._call(endpoint, {"payment_id": 1, "receipt_id": "id"}, evidence))

        with patch.object(verifier, "request_verdict", slow):
            running = [call(None) for _ in range(verifier.MAX_CALLS_PER_SHOP)]
            await asyncio.sleep(0)
            self.assertEqual(await asyncio.wait_for(call(None), 2), "review")
            other_shop = call(17)
            release.set()
            self.assertEqual(set(await asyncio.gather(*running, other_shop)), {"approve"})
        self.assertFalse(verifier._running_calls)


class CheckoutTests(unittest.IsolatedAsyncioTestCase):
    async def _tap(self) -> AsyncMock:
        callback = MagicMock(data="pay:card:7", answer=AsyncMock())
        session = MagicMock()
        session.get = AsyncMock(return_value=SimpleNamespace(id=7, user_id=1, reseller_id=None, amount=50000))
        start = AsyncMock(return_value=SimpleNamespace(id=99, verifier_destination="encrypted"))
        ui = {"pay_card_enabled": "1", "card_number": CARD, "pay_card_auto_enabled": "1", "card_auto_webhook_secret": ""}
        with (
            patch.object(shop_handlers, "get_all_settings", AsyncMock(return_value=ui)),
            patch.object(shop_handlers, "start_card_payment", start),
            patch.object(shop_handlers, "_await_order_receipt", AsyncMock()),
        ):
            await shop_handlers.pay_card_cb(callback, session, SimpleNamespace(id=1), None)
        return start

    async def test_a_missing_webhook_secret_stops_only_orders_the_webhook_would_decide(self) -> None:
        (await self._tap()).assert_not_awaited()
        with patch.dict(os.environ, ENV):
            (await self._tap()).assert_awaited_once()


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_the_rows(self) -> None:
        path = Path(__file__).parents[1] / "alembic/versions/0224_verifier_handoff.py"
        spec = importlib.util.spec_from_file_location("migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(text(
                "CREATE TABLE payments (id INTEGER PRIMARY KEY, status TEXT, receipt_at TIMESTAMPTZ, verifier_destination TEXT)"
            ))
            conn.execute(text("INSERT INTO payments (id, status) VALUES (1, 'pending')"))
            migration.upgrade()
            migration.upgrade()
            self.assertIsNone(conn.scalar(text("SELECT verifier_handoff_at FROM payments")))
            self.assertEqual([row["name"] for row in inspect(conn).get_indexes("payments")], [migration.INDEX])
            migration.downgrade()
            migration.downgrade()
            self.assertEqual(conn.scalar(text("SELECT id FROM payments")), 1)
            self.assertNotIn(migration.COLUMN, [row["name"] for row in inspect(conn).get_columns("payments")])
        engine.dispose()
