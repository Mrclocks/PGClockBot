"""An approval whose delivery fails ends the same way from every staff surface: the web panel's order,
payment and deposit pages, the bulk actions and the bot's order list."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from itsdangerous import URLSafeTimedSerializer
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import app as app_module
from app.bot.handlers.admin import _approve_order_bot
from app.db.models import DeliveryFailure, Order, Payment, UserService
from app.services.orders import UNKNOWN_DELIVERY_NOTE, create_custom_order
from app.services.paid_order_recovery import due_failure_ids
from app.services.payment_review_actions import execute_payment_approve, execute_payment_legacy_ok
from app.services.setup_wizard import ensure_web_secret
from app.services.stranded_orders import STRANDED_AFTER, list_stranded_orders
from app.services.table_bulk import bulk_order_action, bulk_payment_action, bulk_retry_delivery
from app.services.undelivered_orders import (
    APPROVED_UNDELIVERED,
    HINT_AUTO,
    HINT_UNKNOWN,
    OUTCOME_UNKNOWN_REFUSAL,
    UndeliveredOrder,
)
from tests.test_paid_order_undelivered import UndeliveredPaidOrderTestCase
from tests.test_update_owner_only import OWNER_SESSION, SESSION_VERSION

OWNER = {"role": "admin", "username": "root"}
CREATED = {"id": 9, "username": "u9", "subscription_url": "https://x/sub/t"}


class StaffApprovalTestCase(UndeliveredPaidOrderTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # The panel imports its pages here. Imported under this class's patches, they would keep the mocks.
        app_module.create_api_app()

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.buyer_notice = AsyncMock()
        self.sent = AsyncMock()
        for target, value in (
            ("app.services.undelivered_orders.send_delivery_to_user", self.buyer_notice),
            ("app.services.payment_settlement.notify_after_settlement", self.sent),
            ("app.api.app.SessionLocal", async_sessionmaker(self.engine, expire_on_commit=False)),
            ("app.api.app.admin_session_version", lambda: SESSION_VERSION),
            ("app.api.app.is_setup_complete", lambda: True),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        cookie = URLSafeTimedSerializer(ensure_web_secret(), salt="pgclock-session").dumps(OWNER_SESSION)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_module.create_api_app()), base_url="http://panel.test",
            headers={"cookie": f"session={cookie}; csrf=token", "x-csrf-token": "token", "origin": "http://panel.test"},
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await super().asyncTearDown()

    async def receipt(self) -> SimpleNamespace:
        order = await create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)
        payment = Payment(
            user_id=1, order_id=order.id, amount=order.amount, status="pending", method="card", receipt_file_id="f"
        )
        self.session.add(payment)
        await self.session.commit()
        return SimpleNamespace(order_id=int(order.id), payment_id=int(payment.id))

    async def failures(self, order_id: int) -> list[DeliveryFailure]:
        self.session.expire_all()
        return list(await self.session.scalars(select(DeliveryFailure).where(DeliveryFailure.order_id == order_id)))

    async def post(self, path: str, data: dict[str, str] | None = None) -> str:
        response = await self.client.post(path, data=data or {})
        self.assertEqual(response.status_code, 303, response.text[:300])
        return unquote(response.headers["location"])

    async def assert_queued_and_told(self, order_id: int) -> None:
        self.assertEqual((await self.fresh(Order, order_id)).status, "paid")
        failures = await self.failures(order_id)
        self.assertEqual(len(failures), 1)
        self.assertIsNotNone(failures[0].next_auto_retry_at)
        self.stuck_notice.assert_awaited_once()
        self.buyer_notice.assert_awaited_once()


class FailedDeliveryAfterApprovalTests(StaffApprovalTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg.create_user = AsyncMock(side_effect=httpx.ConnectError("refused"))

    async def test_the_payments_page_records_the_failure_and_tells_everyone(self) -> None:
        receipt = await self.receipt()
        location = await self.post(f"/payments/{receipt.payment_id}/approve")
        self.assertIn(APPROVED_UNDELIVERED, location.replace("+", " "))
        self.assertIn(HINT_AUTO, location.replace("+", " "))
        await self.assert_queued_and_told(receipt.order_id)

    async def test_the_orders_page_records_the_failure(self) -> None:
        receipt = await self.receipt()
        await self.post(f"/orders/{receipt.order_id}/approve")
        await self.assert_queued_and_told(receipt.order_id)

    async def test_an_order_approved_without_a_receipt_records_the_failure(self) -> None:
        order = await create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)
        order_id = int(order.id)
        await self.post(f"/orders/{order_id}/approve")
        await self.assert_queued_and_told(order_id)

    async def test_the_deposit_page_records_the_failure_and_leaves_the_decided_receipt(self) -> None:
        receipt = await self.receipt()
        location = await self.post(f"/deposits/payment/{receipt.payment_id}", {"do": "approve"})
        self.assertTrue(location.startswith("/finance?tab=payments&err="), location)
        await self.assert_queued_and_told(receipt.order_id)

    async def test_the_bots_order_list_records_the_failure(self) -> None:
        receipt = await self.receipt()
        order = await self.fresh(Order, receipt.order_id)
        with self.assertRaises(UndeliveredOrder):
            await _approve_order_bot(self.session, order, SimpleNamespace(), reviewer_tg=5)
        await self.assert_queued_and_told(receipt.order_id)

    async def test_a_failed_item_of_a_bulk_approval_does_not_spoil_the_delivered_ones(self) -> None:
        for bulk, key in ((bulk_order_action, "order_id"), (bulk_payment_action, "payment_id")):
            with self.subTest(bulk=bulk.__name__):
                self.sent.reset_mock()
                good, bad = await self.receipt(), await self.receipt()
                self.pg.create_user = AsyncMock(side_effect=[CREATED | {"id": good.order_id}, httpx.ConnectError("x")])
                result = await bulk(self.session, OWNER, [getattr(good, key), getattr(bad, key)], "approve")
                self.assertEqual(result, (1, 1))
                self.assertEqual(self.sent.await_count, 1)
                self.assertEqual(int(self.sent.await_args.args[1].id), good.payment_id)
                self.assertEqual(len(await self.failures(bad.order_id)), 1)
                self.assertEqual(await self.failures(good.order_id), [])


class UnknownOutcomeAfterApprovalTests(StaffApprovalTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg.create_user = AsyncMock(side_effect=httpx.ReadTimeout("no answer"))

    async def test_no_general_action_creates_a_second_account(self) -> None:
        receipt = await self.receipt()
        location = await self.post(f"/payments/{receipt.payment_id}/approve")
        self.assertIn(HINT_UNKNOWN, location.replace("+", " "))
        self.assertEqual((await self.fresh(Payment, receipt.payment_id)).review_note, UNKNOWN_DELIVERY_NOTE)
        self.pg.create_user = AsyncMock(return_value=CREATED)

        location = await self.post(f"/orders/{receipt.order_id}/approve")
        self.assertIn(OUTCOME_UNKNOWN_REFUSAL, location.replace("+", " "))
        with self.assertRaisesRegex(ValueError, "نامعلوم"):
            await _approve_order_bot(
                self.session, await self.fresh(Order, receipt.order_id), SimpleNamespace(), reviewer_tg=5
            )
        self.assertEqual(await bulk_order_action(self.session, OWNER, [receipt.order_id], "approve"), (0, 1))
        self.assertEqual(await bulk_retry_delivery(self.session, OWNER, [receipt.order_id]), (0, 1))
        self.pg.create_user.assert_not_awaited()

    async def test_a_person_can_still_decide_to_deliver_it(self) -> None:
        receipt = await self.receipt()
        await self.post(f"/payments/{receipt.payment_id}/approve")
        self.pg.create_user = AsyncMock(return_value=CREATED)
        with patch("app.services.delivery.send_delivery_to_user", AsyncMock()):
            await self.post(f"/orders/{receipt.order_id}/retry-delivery")
        services = await self.session.scalars(
            select(UserService).where(UserService.remark == f"order:{receipt.order_id}")
        )
        self.assertEqual(len(list(services)), 1)


class RefusedApprovalTests(StaffApprovalTestCase):
    async def test_a_payment_that_was_not_approved_records_nothing(self) -> None:
        receipt = await self.receipt()
        with patch("app.api.order_review_pages.approve_payment", AsyncMock(side_effect=ValueError("این پرداخت قابل تأیید نیست"))):
            location = await self.post(f"/payments/{receipt.payment_id}/approve")
        self.assertIn("قابل تأیید نیست", location.replace("+", " "))
        self.assertEqual(await self.failures(receipt.order_id), [])
        self.stuck_notice.assert_not_awaited()
        self.buyer_notice.assert_not_awaited()


    async def test_an_approval_that_broke_before_it_was_saved_stays_waiting(self) -> None:
        receipt = await self.receipt()
        payment = await self.session.get(Payment, receipt.payment_id)
        for action in (execute_payment_approve, execute_payment_legacy_ok):
            with self.subTest(action=action.__name__), \
                    patch("app.services.orders.record_approval", AsyncMock(side_effect=RuntimeError("broken"))):
                result = await action(self.session, payment, reviewer_tg=5, bot=SimpleNamespace())
            self.assertFalse(result.ok)
            self.assertEqual((await self.fresh(Payment, receipt.payment_id)).status, "pending")
            self.assertEqual(await self.failures(receipt.order_id), [])
            payment = await self.session.get(Payment, receipt.payment_id, populate_existing=True)
        self.stuck_notice.assert_not_awaited()


class StrandedOrderTests(StaffApprovalTestCase):
    async def paid_order(self, *, age: timedelta, payment_status: str = "approved", **values: int) -> int:
        receipt = await self.receipt()
        await self.session.execute(update(Payment).where(Payment.id == receipt.payment_id).values(status=payment_status))
        await self.session.execute(update(Order).where(Order.id == receipt.order_id).values(
            status="paid", updated_at=datetime.now(timezone.utc) - age, **values,
        ))
        await self.session.commit()
        return receipt.order_id

    async def test_a_paid_order_nobody_works_on_is_listed_once_and_only_for_staff(self) -> None:
        old = await self.paid_order(age=STRANDED_AFTER * 2)
        fresh = await self.paid_order(age=timedelta(0))
        unpaid = await self.paid_order(age=STRANDED_AFTER * 2, payment_status="rejected")
        now = datetime.now(timezone.utc)
        self.assertEqual(await list_stranded_orders(self.session, now=now), 1)
        self.assertEqual(await list_stranded_orders(self.session, now=now), 0)
        self.assertEqual([len(await self.failures(order)) for order in (old, fresh, unpaid)], [1, 0, 0])
        self.assertEqual(await due_failure_ids(self.session, now=now + timedelta(days=2)), [])

    async def test_an_order_staff_closed_is_not_listed_again(self) -> None:
        order_id = await self.paid_order(age=STRANDED_AFTER * 2)
        now = datetime.now(timezone.utc)
        await list_stranded_orders(self.session, now=now)
        await self.session.execute(update(DeliveryFailure).values(resolved_at=now))
        await self.session.commit()
        self.assertEqual(await list_stranded_orders(self.session, now=now), 0)
        self.assertEqual(len(await self.failures(order_id)), 1)

    async def test_a_shops_order_is_listed_for_that_shop(self) -> None:
        order_id = await self.paid_order(age=STRANDED_AFTER * 2, reseller_id=3)
        await list_stranded_orders(self.session, now=datetime.now(timezone.utc))
        self.assertEqual((await self.failures(order_id))[0].reseller_id, 3)
