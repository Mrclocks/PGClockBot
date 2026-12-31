"""Outbound card review contract, shop boundaries and staff fallback."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from app.db.models import Order, Payment
from app.services import receipt_verifier as verifier
from app.services import receipt_verifier_config as config
from app.services import receipts
from app.services.approval_rule import ApprovalLimits
from app.services.receipt_risk import ReceiptRisk
from app.services.orders import start_card_payment
from tests.test_payment_claims import PaymentClaimCase
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.test_scheduled_approval import ApprovalTestCase

CARD = "1234567890123456"
ENV = {"RECEIPT_VERIFIER_MAIN_URL": "https://example.invalid/review", "RECEIPT_VERIFIER_MAIN_TOKEN": "x" * 40}
RISK = ReceiptRisk("low", ())
PHOTO = verifier.Evidence(None, b"photo", False, RISK, ApprovalLimits(100000, False))


class ContractTests(PostgresTestCase):
    @patch.dict(os.environ, ENV)
    async def test_only_a_matching_strict_reply_can_decide(self) -> None:
        async with self.Session() as session:
            endpoint = (await config.route_of(session, None)).endpoint
            self.assertIsNotNone(endpoint)
            self.assertIsNone(await config.route_of(session, 17))
            self.assertIsNone(await verifier.destination_for_verifier(session, 17, CARD))
        for decision, key, expected in [("approve", "id", "approve"), ("reject", "id", "reject"), ("approve", "other", None)]:
            def respond(request: httpx.Request) -> httpx.Response:
                self.assertEqual(request.headers["idempotency-key"], "id")
                self.assertEqual(request.headers["authorization"], "Bearer " + "x" * 40)
                body = json.dumps({"receipt_id": key, "decision": decision}).encode()
                return httpx.Response(200, stream=httpx.ByteStream(body))

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                if expected:
                    self.assertEqual(await verifier.request_verdict(client, endpoint, {"receipt_id": "id"}), expected)
                else:
                    with self.assertRaises(verifier.UnusableReply):
                        await verifier.request_verdict(client, endpoint, {"receipt_id": "id"})

    @patch.dict(os.environ, ENV)
    async def test_incomplete_configuration_reserves_manual_review(self) -> None:
        os.environ["RECEIPT_VERIFIER_MAIN_URL"] = "http://example.invalid"
        async with self.Session() as session:
            self.assertIsNone((await config.route_of(session, None)).endpoint)
            self.assertIsNotNone(await verifier.destination_for_verifier(session, None, ""))
            self.assertNotEqual(await verifier.destination_for_verifier(session, None, CARD), CARD)


@patch.dict(os.environ, ENV)
class VerificationTests(ApprovalTestCase):
    async def test_history_is_limited_to_customer_and_shop_and_no_timed_approval(self) -> None:
        async with self.Session() as session:
            user = await self._user(session)
            payment = await self._receipt(session, user=user)
            payment.verifier_destination = await verifier.destination_for_verifier(session, None, CARD)
            await self._receipt(session, user=user, order_status="delivered")
            await self._receipt(session, user=user, shop=self.shop_a.id, order_status="delivered")
            await self._receipt(session, order_status="delivered")
            await session.commit()
            self.assertEqual(await self._due(session), [])
            with patch.object(verifier, "request_verdict", AsyncMock(return_value="approve")) as post:
                self.assertEqual(await verifier.verify_photo(session, payment, PHOTO), "approve")
                payload = post.await_args.args[2]
                self.assertEqual(payload["destination_card"], CARD)
                self.assertEqual(payload["receipt_at"], payment.receipt_at.isoformat())
                self.assertEqual(payload["amount"], payment.amount)
                self.assertEqual(payload["max_amount"], 100000)
                self.assertEqual(payload["paid_order_count"], 1)
                self.assertEqual(payload["risk"]["level"], "low")
                self.assertFalse(payload["duplicate"])
                self.assertEqual(base64.b64decode(payload["image_base64"]), b"photo")

    async def test_wrong_shop_or_customer_never_sends_image(self) -> None:
        async with self.Session() as session:
            wrong_shop = await self._receipt(session, shop=self.shop_a.id)
            wrong_user = await self._receipt(session)
            order = await session.get(Order, wrong_user.order_id)
            order.user_id = (await self._user(session)).id
            with patch.object(verifier, "request_verdict", AsyncMock()) as post:
                for payment in (wrong_shop, wrong_user):
                    payment.verifier_destination = await verifier.destination_for_verifier(session, None, CARD)
                    await session.commit()
                    self.assertEqual(await verifier.verify_photo(session, payment, PHOTO), "review")
                post.assert_not_awaited()

    async def test_staff_wins_during_request(self) -> None:
        async with self.Session() as session:
            payment = await self._receipt(session)
            payment.verifier_destination = await verifier.destination_for_verifier(session, None, CARD)
            await session.commit()

            async def decide(*args: object) -> str:
                self.assertFalse(session.in_transaction())
                async with self.Session() as other:
                    row = await other.get(Payment, payment.id)
                    row.status = "rejected"
                    await other.commit()
                return "approve"

            with patch.object(verifier, "request_verdict", decide):
                self.assertEqual(await verifier.verify_photo(session, payment, PHOTO), "review")
                self.assertEqual(payment.status, "rejected")

    async def test_review_and_network_failure_never_fall_through_to_local_approval(self) -> None:
        async with self.Session() as session:
            payment = await self._receipt(session)
            payment.verifier_destination = await verifier.destination_for_verifier(session, None, CARD)
            await session.commit()
            with (
                patch.object(verifier, "request_verdict", AsyncMock(side_effect=["review", TimeoutError(), ValueError()])),
                patch.object(receipts, "notify_pending_approval", AsyncMock()) as staff,
                patch.object(receipts, "report_new_order", AsyncMock()),
                patch.object(receipts, "_approves_at_once", AsyncMock()) as local,
            ):
                for _ in range(3):
                    payment.verifier_handoff_at = None  # each round stands for a new receipt
                    await session.commit()
                    await receipts.process_receipt(session, payment, bot=None, user_tg_id=None, evidence=PHOTO)
                    await session.refresh(payment)
                self.assertEqual(staff.await_count, 3)
                local.assert_not_awaited()
                self.assertEqual(payment.status, "pending")

    async def test_decisions_use_existing_handlers_and_respect_holds(self) -> None:
        async with self.Session() as session:
            payment = await self._receipt(session)
            payment.verifier_destination = await verifier.destination_for_verifier(session, None, CARD)
            await session.commit()
            with (
                patch.object(verifier, "request_verdict", AsyncMock(side_effect=["approve", "approve", "reject"])),
                patch.object(receipts, "notify_pending_approval", AsyncMock()) as staff,
                patch.object(receipts, "report_new_order", AsyncMock()),
                patch.object(receipts, "_passes_safeguards", AsyncMock(side_effect=[False, True])),
                patch.object(receipts, "auto_approve_receipt", AsyncMock()) as approve,
                patch.object(receipts, "reject_payment", AsyncMock()) as reject,
                patch.object(receipts, "notify_verifier_rejected", AsyncMock()),
                patch.object(receipts, "tell_payer_rejected", AsyncMock()),
            ):
                for _ in range(3):
                    await receipts.process_receipt(session, payment, bot=None, user_tg_id=None, evidence=PHOTO)
                staff.assert_awaited_once()
                approve.assert_awaited_once()
                reject.assert_awaited_once()


@patch.dict(os.environ, ENV)
class CheckoutTests(PaymentClaimCase):
    async def test_photo_reaches_verifier_once_and_rejection_closes_order(self) -> None:
        order = await self.add_order(73, "pending")
        payment = await start_card_payment(self.session, order, 1, destination=CARD)
        self.assertNotEqual(payment.verifier_destination, CARD)
        bot = AsyncMock()
        bot.get_file.return_value.file_path = "fake.jpg"
        bot.download_file.return_value = io.BytesIO(b"photo")
        with patch.object(verifier, "request_verdict", AsyncMock(return_value="reject")) as post:
            await receipts.submit_receipt(self.session, payment, bot=bot, file_id="photo", first_only=True)
            await self.session.refresh(payment)
            await self.session.refresh(order)
            self.assertEqual(payment.status, "rejected")
            self.assertEqual(order.status, "rejected")
            with self.assertRaises(ValueError):
                await receipts.submit_receipt(self.session, payment, bot=bot, file_id="photo", first_only=True)
            post.assert_awaited_once()
            self.assertEqual(post.await_args.args[2]["destination_card"], CARD)


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = Path(__file__).parents[1] / "alembic/versions/0223_receipt_verifier.py"
        spec = importlib.util.spec_from_file_location("migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(text("CREATE TABLE payments (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO payments VALUES (1)"))
            migration.upgrade()
            migration.upgrade()
            self.assertIsNone(conn.scalar(text("SELECT verifier_destination FROM payments")))
            migration.downgrade()
            self.assertEqual(conn.scalar(text("SELECT id FROM payments")), 1)
            self.assertEqual([col["name"] for col in inspect(conn).get_columns("payments")], ["id"])
        engine.dispose()
