"""Regression tests for PSP review routing, delivery failure recording, bulk notices, and unified receipt counts."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage
from sqlalchemy import select

from app.db.models import (
    BotUser,
    DeliveryFailure,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentSettlement,
    PaymentStatus,
    ResellerProfile,
    Role,
    SettlementStatus,
)
from app.services.action_center import build_action_center
from app.services.delivery import _ClassicDelivery, RichDeliveryOutcome, send_delivery_to_user
from app.services.finance_reports import shop_ops_snapshot
from app.services.notifications import _dispatch_dual_notify, _send_to_chats
from app.services.operator_queues import count_pending_receipts
from app.services.payment_providers.base import VerifyResult
from app.services.payment_settlement import (
    CHANNEL_PSP,
    idem_key_psp,
    notify_after_settlement,
    poll_psp_settlements,
)
from app.services.psp_settlement_review import REVIEW_IN_PROGRESS_MESSAGE, is_in_review, send_to_review
from app.services.reseller_bots import ShopBotUnavailable
from app.services.secret_box import seal_bot_token
from app.services.table_bulk import bulk_payment_action
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users


class PspDeliveryAndNoticeFixesTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9301, 9302)

    async def test_poll_missing_gateway_moves_settlement_to_review_and_notifies_both_sides(self) -> None:
        async with self.Session() as session:
            user = BotUser(
                telegram_id=8101, username="payer1", full_name="Payer One", referral_code="p1", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            payment = Payment(
                user_id=user.id,
                amount=100_000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9301,
            )
            session.add(payment)
            await session.flush()
            settlement = PaymentSettlement(
                payment_id=int(payment.id),
                shop_owner_id=9301,
                tenant_key=9301,
                channel=CHANNEL_PSP,
                provider="blupal",
                gateway_id="deleted-gw",
                status=SettlementStatus.AWAITING.value,
                amount=100_000,
                currency="IRT",
                idempotency_key=idem_key_psp(int(payment.id)),
                external_ref="987654",
                checkout_url="https://blupal.top/payment/abc",
            )
            session.add(settlement)
            await set_settings_bulk(session, {"psp_gateways": "[]", "pay_psp_enabled": "1"}, reseller_id=9301)
            await session.commit()
            sid = int(settlement.id)

        staff_notify = AsyncMock(return_value=1)
        payer_notify = AsyncMock(return_value=True)
        with (
            patch("app.services.notifications.notify_settlement_review", staff_notify),
            patch("app.services.payer_notify.notify_payer", payer_notify),
        ):
            async with self.Session() as session:
                settled = await poll_psp_settlements(session)
                self.assertEqual(settled, 0)
                row = await session.get(PaymentSettlement, sid)
                assert row is not None
                self.assertTrue(is_in_review(row))
                self.assertEqual(row.error_message, "review:gateway_missing")

        staff_notify.assert_awaited_once()
        payer_notify.assert_awaited_once()
        self.assertEqual(payer_notify.await_args.kwargs["shop_id"], 9301)
        self.assertEqual(payer_notify.await_args.kwargs["body"], REVIEW_IN_PROGRESS_MESSAGE)

    async def test_send_to_review_notifies_customer_once_idempotently(self) -> None:
        async with self.Session() as session:
            user = BotUser(
                telegram_id=8102, username="payer2", full_name="Payer Two", referral_code="p2", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            payment = Payment(
                user_id=user.id,
                amount=50_000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=None,
            )
            session.add(payment)
            await session.flush()
            settlement = PaymentSettlement(
                payment_id=int(payment.id),
                shop_owner_id=None,
                tenant_key=0,
                channel=CHANNEL_PSP,
                provider="blupal",
                status=SettlementStatus.AWAITING.value,
                amount=50_000,
                currency="IRT",
                idempotency_key=idem_key_psp(int(payment.id)),
                external_ref="111222",
            )
            session.add(settlement)
            await session.commit()
            sid = int(settlement.id)

        staff_notify = AsyncMock(return_value=1)
        payer_notify = AsyncMock(return_value=True)
        verified = VerifyResult(False, "111222", review_reason="amount_mismatch")
        with (
            patch("app.services.notifications.notify_settlement_review", staff_notify),
            patch("app.services.payer_notify.notify_payer", payer_notify),
        ):
            async with self.Session() as session:
                row = await session.get(PaymentSettlement, sid)
                assert row is not None
                await send_to_review(session, row, "amount_mismatch", verified=verified)
                await send_to_review(session, row, "amount_mismatch", verified=verified)

        self.assertEqual(staff_notify.await_count, 1)
        self.assertEqual(payer_notify.await_count, 1)

    async def test_notify_after_settlement_records_delivery_failure_when_shop_bot_unavailable(self) -> None:
        async with self.Session() as session:
            user = BotUser(
                telegram_id=8103,
                username="payer3",
                full_name="Payer Three",
                referral_code="p3",
                role=Role.USER.value,
                reseller_id=9301,
            )
            session.add(user)
            await session.flush()
            order = Order(
                user_id=user.id,
                reseller_id=9301,
                amount=75_000,
                status=OrderStatus.DELIVERED.value,
            )
            session.add(order)
            await session.flush()
            payment = Payment(
                user_id=user.id,
                order_id=order.id,
                amount=75_000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.APPROVED.value,
                is_wallet_topup=False,
            )
            session.add(payment)
            await session.commit()
            pid, oid = int(payment.id), int(order.id)

        with patch(
            "app.services.reseller_bots.open_notify_bot_for_user",
            AsyncMock(side_effect=ShopBotUnavailable("ربات این فروشگاه در دسترس نیست")),
        ):
            async with self.Session() as session:
                payment = await session.get(Payment, pid)
                order = await session.get(Order, oid)
                assert payment is not None and order is not None
                await notify_after_settlement(session, payment, order)

        async with self.Session() as session:
            failures = (
                await session.scalars(
                    select(DeliveryFailure).where(
                        DeliveryFailure.order_id == oid,
                        DeliveryFailure.resolved_at.is_(None),
                    )
                )
            ).all()
            self.assertEqual(len(failures), 1)
            self.assertIn("ربات این فروشگاه", failures[0].error)

    async def test_send_delivery_to_user_raises_when_classic_delivery_does_not_reach_buyer(self) -> None:
        async with self.Session() as session:
            user = BotUser(
                telegram_id=8104, username="payer4", full_name="Payer Four", referral_code="p4", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            order = Order(user_id=user.id, amount=50_000, status=OrderStatus.DELIVERED.value)
            session.add(order)
            await session.commit()
            oid = int(order.id)

        fake_bot = MagicMock()
        with (
            patch(
                "app.services.delivery.build_delivery_content",
                AsyncMock(
                    return_value={
                        "text": "ok",
                        "send_kw": {},
                        "detail_text": None,
                        "ui": {},
                        "sub_url": "https://sub.test/abc",
                        "sub_info": None,
                        "is_subscription": True,
                    }
                ),
            ),
            patch("app.services.delivery._buyer_reply_markup", AsyncMock(return_value=None)),
            patch("app.services.delivery._send_rich_delivery", AsyncMock(return_value=RichDeliveryOutcome.REFUSED)),
            patch(
                "app.services.delivery._deliver_subscription_classic",
                AsyncMock(return_value=_ClassicDelivery("ok", False, "https://sub.test/abc", None)),
            ),
            patch("app.services.delivery.deliver_wireguard", AsyncMock()),
        ):
            async with self.Session() as session:
                order = await session.get(Order, oid)
                with self.assertRaises(RuntimeError):
                    await send_delivery_to_user(fake_bot, 8104, session, None, order)

    async def test_bulk_payment_approve_and_reject_send_notifications(self) -> None:
        async with self.Session() as session:
            user = BotUser(
                telegram_id=8105, username="payer5", full_name="Payer Five", referral_code="p5", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            p_approve = Payment(
                user_id=user.id,
                amount=40_000,
                method=PaymentMethod.CARD.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                receipt_file_id="rcpt-1",
            )
            p_reject = Payment(
                user_id=user.id,
                amount=30_000,
                method=PaymentMethod.CARD.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                receipt_file_id="rcpt-2",
            )
            session.add_all([p_approve, p_reject])
            await session.commit()
            pid_ok, pid_no, uid = int(p_approve.id), int(p_reject.id), int(user.id)

        staff = {"role": "admin", "username": "root"}
        approve_notify = AsyncMock()
        reject_notify = AsyncMock(return_value=True)
        with (
            patch("app.services.payment_settlement.notify_after_settlement", approve_notify),
            patch("app.services.payer_notify.notify_payer", reject_notify),
        ):
            async with self.Session() as session:
                ok_a, fail_a = await bulk_payment_action(session, staff, [pid_ok], "approve")
                ok_r, fail_r = await bulk_payment_action(session, staff, [pid_no], "reject")

        self.assertEqual((ok_a, fail_a), (1, 0))
        self.assertEqual((ok_r, fail_r), (1, 0))
        approve_notify.assert_awaited_once()
        self.assertEqual(int(approve_notify.await_args.args[1].id), pid_ok)
        reject_notify.assert_awaited_once()
        self.assertEqual(reject_notify.await_args.args[1], uid)

    async def test_send_to_chats_retries_once_on_short_retry_after(self) -> None:
        bot = MagicMock()
        sent_msg = SimpleNamespace(message_id=42, chat=SimpleNamespace(id=555))
        retry_err = TelegramRetryAfter(method=SendMessage(chat_id=555, text="hi"), message="flood", retry_after=0.01)
        bot.send_message = AsyncMock(side_effect=[retry_err, sent_msg])
        sent: list = []
        count = await _send_to_chats(bot, [555], "hello", sent_messages=sent)
        self.assertEqual(count, 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(bot.send_message.await_count, 2)

    async def test_dispatch_dual_notify_reuses_live_bot_for_sealed_shop_token(self) -> None:
        raw_token = "123456789:AAExampleShopTokenForComparisonTest"
        sealed = seal_bot_token(raw_token)
        async with self.Session() as session:
            profile = ResellerProfile(
                user_id=9301,
                is_active=True,
                bot_token=sealed,
                bot_admin_ids="9301",
                web_permissions=json.dumps(["payments", "orders", "tickets"]),
            )
            session.add(profile)
            await session.commit()

        live_bot = MagicMock()
        live_bot.token = raw_token
        live_bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=10, chat=SimpleNamespace(id=9301)))
        open_reseller_bot = AsyncMock()
        with (
            patch("app.services.reseller_bots.open_notify_bot_for_reseller", open_reseller_bot),
            patch("app.services.notifications.notify_enabled", AsyncMock(return_value=True)),
        ):
            async with self.Session() as session:
                count = await _dispatch_dual_notify(
                    live_bot,
                    session,
                    "notify_new_ticket",
                    "test ticket",
                    ticket_reseller_id=9301,
                )

        self.assertGreaterEqual(count, 1)
        open_reseller_bot.assert_not_awaited()

    async def test_action_center_and_finance_reports_match_operator_queues_excluding_demo(self) -> None:
        async with self.Session() as session:
            real_user = BotUser(
                telegram_id=8106, username="real", full_name="Real", referral_code="real6", role=Role.USER.value
            )
            demo_user = BotUser(
                telegram_id=8107,
                username="demo",
                full_name="Demo",
                referral_code="demo7",
                role=Role.USER.value,
                is_demo=True,
            )
            session.add_all([real_user, demo_user])
            await session.flush()
            session.add_all(
                [
                    Payment(
                        user_id=real_user.id,
                        amount=20_000,
                        method=PaymentMethod.CARD.value,
                        status=PaymentStatus.PENDING.value,
                        is_wallet_topup=True,
                        receipt_file_id="real-rcpt",
                    ),
                    Payment(
                        user_id=demo_user.id,
                        amount=20_000,
                        method=PaymentMethod.CARD.value,
                        status=PaymentStatus.PENDING.value,
                        is_wallet_topup=True,
                        receipt_file_id="demo-rcpt",
                    ),
                ]
            )
            await session.commit()

        async with self.Session() as session:
            queue_count = await count_pending_receipts(session, shop_id=None)
            action = await build_action_center(session, reseller_id=None)
            report = await shop_ops_snapshot(session, reseller_id=None)
            other_shop_action = await build_action_center(session, reseller_id=9302)

        self.assertEqual(queue_count, 1)
        self.assertEqual(action["pending"], 1)
        self.assertEqual(report["pending_receipts"], 1)
        self.assertEqual(other_shop_action["pending"], 0)

    async def test_receipt_category_counts_filtering_and_psp_review_queue(self) -> None:
        from app.services.operator_queues import (
            count_psp_review_settlements,
            pending_receipt_category_counts,
            pending_receipts_page,
            psp_review_settlements_page,
        )

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8108, username="catu", full_name="Cat User", referral_code="cat8", role=Role.USER.value
            )
            demo = BotUser(
                telegram_id=8109,
                username="catd",
                full_name="Cat Demo",
                referral_code="cat9",
                role=Role.USER.value,
                is_demo=True,
            )
            session.add_all([user, demo])
            await session.flush()
            o_buy = Order(user_id=user.id, amount=10_000, status=OrderStatus.AWAITING_APPROVAL.value)
            o_ren = Order(user_id=user.id, amount=10_000, status=OrderStatus.AWAITING_APPROVAL.value, note="renew:1")
            o_add = Order(user_id=user.id, amount=10_000, status=OrderStatus.AWAITING_APPROVAL.value, note="svc_addon:1")
            o_res = Order(user_id=user.id, amount=10_000, status=OrderStatus.AWAITING_APPROVAL.value, note="reseller_app:1")
            session.add_all([o_buy, o_ren, o_add, o_res])
            await session.flush()
            payments = [
                Payment(user_id=user.id, order_id=o_buy.id, amount=10_000, receipt_file_id="f1"),
                Payment(user_id=user.id, order_id=o_ren.id, amount=10_000, receipt_file_id="f2"),
                Payment(user_id=user.id, amount=10_000, is_wallet_topup=True, receipt_file_id="f3"),
                Payment(user_id=user.id, order_id=o_add.id, amount=10_000, receipt_file_id="f4"),
                Payment(user_id=user.id, order_id=o_res.id, amount=10_000, receipt_file_id="f5"),
                Payment(user_id=demo.id, amount=10_000, is_wallet_topup=True, receipt_file_id="f_demo"),
            ]
            session.add_all(payments)
            await session.flush()
            session.add(
                PaymentSettlement(
                    payment_id=int(payments[0].id),
                    shop_owner_id=None,
                    tenant_key=0,
                    channel=CHANNEL_PSP,
                    provider="blupal",
                    status=SettlementStatus.FAILED.value,
                    error_message="review:gateway_missing",
                    amount=10_000,
                    currency="IRT",
                    idempotency_key=idem_key_psp(int(payments[0].id)),
                    external_ref="777",
                )
            )
            await session.commit()

        async with self.Session() as session:
            counts = await pending_receipt_category_counts(session, shop_id=None)
            wallet_page = await pending_receipts_page(session, shop_id=None, page=0, category="wallet")
            psp_count = await count_psp_review_settlements(session, shop_id=None)
            psp_page = await psp_review_settlements_page(session, shop_id=None, page=0)
            other_shop_psp = await count_psp_review_settlements(session, shop_id=9301)

        self.assertEqual(counts, {"purchase": 1, "renew": 1, "wallet": 1, "addon": 1, "reseller": 1})
        self.assertEqual(wallet_page.total, 1)
        self.assertEqual(psp_count, 1)
        self.assertEqual(psp_page.total, 1)
        self.assertEqual(other_shop_psp, 0)

    async def test_psp_review_queue_drops_settlement_once_staff_decided_its_payment(self) -> None:
        from app.services.operator_queues import count_psp_review_settlements, psp_review_settlements_page

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8131, username="rvq", full_name="Review Queue", referral_code="rvq1", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            statuses = (PaymentStatus.PENDING, PaymentStatus.APPROVED, PaymentStatus.REJECTED)
            payments = [
                Payment(user_id=user.id, amount=10_000, is_wallet_topup=True, status=status.value)
                for status in statuses
            ]
            session.add_all(payments)
            await session.flush()
            session.add_all(
                PaymentSettlement(
                    payment_id=int(payment.id),
                    shop_owner_id=None,
                    tenant_key=0,
                    channel=CHANNEL_PSP,
                    provider="blupal",
                    status=SettlementStatus.FAILED.value,
                    error_message="review:gateway_missing",
                    amount=10_000,
                    currency="IRT",
                    idempotency_key=idem_key_psp(int(payment.id)),
                )
                for payment in payments
            )
            await session.commit()
            pending_id = int(payments[0].id)

        async with self.Session() as session:
            count = await count_psp_review_settlements(session, shop_id=None)
            page = await psp_review_settlements_page(session, shop_id=None, page=0)

        self.assertEqual(count, 1)
        self.assertEqual([row[0].payment_id for row in page.items], [pending_id])

    async def test_blupal_persistent_errors_alert_once_and_review_near_window_end(self) -> None:
        from datetime import datetime, timedelta, timezone

        import httpx

        from app.services.payment_providers import blupal
        from app.services.payment_settlement import PSP_POLL_ERROR_ALERT_THRESHOLD, PSP_POLL_WINDOW

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8110, username="bp1", full_name="BP One", referral_code="bp10", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            payment = Payment(
                user_id=user.id,
                amount=100_000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9301,
            )
            session.add(payment)
            await session.flush()
            settlement = PaymentSettlement(
                payment_id=int(payment.id),
                shop_owner_id=9301,
                tenant_key=9301,
                channel=CHANNEL_PSP,
                provider="blupal",
                gateway_id="blue",
                status=SettlementStatus.AWAITING.value,
                amount=100_000,
                currency="IRT",
                idempotency_key=idem_key_psp(int(payment.id)),
                external_ref="555001",
                provider_payload=json.dumps({"poll_errors": PSP_POLL_ERROR_ALERT_THRESHOLD - 1}),
            )
            session.add(settlement)
            await set_settings_bulk(
                session,
                {
                    "psp_gateways": json.dumps(
                        [{"id": "blue", "provider": "blupal", "merchant_id": "blu_live_key", "enabled": True}]
                    ),
                    "pay_psp_enabled": "1",
                },
                reseller_id=9301,
            )
            await session.commit()
            sid = int(settlement.id)

        staff_notify = AsyncMock(return_value=1)
        payer_notify = AsyncMock(return_value=True)
        failing_client = MagicMock()
        failing_client.get = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
        with (
            patch.object(blupal, "_http", return_value=failing_client),
            patch("app.services.notifications.notify_settlement_review", staff_notify),
            patch("app.services.payer_notify.notify_payer", payer_notify),
        ):
            async with self.Session() as session:
                await poll_psp_settlements(session)
                row = await session.get(PaymentSettlement, sid)
                assert row is not None
                self.assertEqual(row.status, SettlementStatus.AWAITING.value)
                self.assertEqual(staff_notify.await_count, 1)
                # Polling again does not spam staff.
                row.next_check_at = None
                await session.commit()
                await poll_psp_settlements(session)
                self.assertEqual(staff_notify.await_count, 1)
                # Near end of 48h window, persistent error moves settlement to review.
                row.created_at = datetime.now(timezone.utc) - (PSP_POLL_WINDOW - timedelta(minutes=30))
                row.next_check_at = None
                await session.commit()
                await poll_psp_settlements(session)
                await session.refresh(row)
                self.assertTrue(is_in_review(row))
                self.assertEqual(row.error_message, "review:poll_error_expired")
                payer_notify.assert_awaited_once()

    async def test_poll_psp_settlements_concurrent_with_session_factory(self) -> None:
        import httpx

        from app.services.payment_providers import blupal

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8111, username="conc", full_name="Conc", referral_code="conc11", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            await set_settings_bulk(
                session,
                {
                    "psp_gateways": json.dumps(
                        [{"id": "blue", "provider": "blupal", "merchant_id": "blu_live_key", "enabled": True}]
                    ),
                    "pay_psp_enabled": "1",
                },
                reseller_id=9301,
            )
            for idx, ref in enumerate(("9001", "9002"), start=1):
                p = Payment(
                    user_id=user.id,
                    amount=50_000,
                    method=PaymentMethod.PSP.value,
                    status=PaymentStatus.PENDING.value,
                    is_wallet_topup=True,
                    wallet_shop_id=9301,
                )
                session.add(p)
                await session.flush()
                session.add(
                    PaymentSettlement(
                        payment_id=int(p.id),
                        shop_owner_id=9301,
                        tenant_key=9301,
                        channel=CHANNEL_PSP,
                        provider="blupal",
                        gateway_id="blue",
                        status=SettlementStatus.AWAITING.value,
                        amount=50_000,
                        currency="IRT",
                        idempotency_key=f"psp:conc:{idx}:{p.id}",
                        external_ref=ref,
                    )
                )
            await session.commit()

        outer_in_transaction: list[bool] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            outer_in_transaction.append(outer.in_transaction())
            inv_id = int(request.url.path.rstrip("/").split("/")[-1])
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "invoice_id": inv_id,
                    "mode": "live",
                    "status": "PAID",
                    "amount": 500_000,
                    "transaction_id": inv_id + 1000,
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            with (
                patch.object(blupal, "_http", return_value=client),
                patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
            ):
                async with self.Session() as outer:
                    settled = await poll_psp_settlements(outer, session_factory=self.Session, concurrency=2)
        self.assertEqual(settled, 2)
        # The batch read is closed before the gateway calls, not held open across them.
        self.assertEqual(outer_in_transaction, [False, False])

    async def test_notify_payer_enqueues_durable_retry_and_delivers_via_notice_queue(self) -> None:
        from app.db.models import CustomerNotice
        from app.services.customer_action_notices import PAYER_NOTICE_ACTION, deliver_notice
        from app.services.customer_notice_queue import STATUS_PENDING, STATUS_SENT, process_notice_batch
        from app.services.payer_notify import notify_payer

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8112, username="retryu", full_name="Retry User", referral_code="rt12", role=Role.USER.value
            )
            session.add(user)
            await session.commit()
            uid = int(user.id)

        with patch(
            "app.services.reseller_bots.open_notify_bot_for_user",
            AsyncMock(side_effect=ShopBotUnavailable("bot offline")),
        ):
            async with self.Session() as session:
                ok = await notify_payer(session, uid, title="❌ پرداخت رد شد", body="رسید نامعتبر است", shop_id=None)
        self.assertFalse(ok)

        async with self.Session() as session:
            queued = (await session.scalars(select(CustomerNotice).where(CustomerNotice.bot_user_id == uid))).all()
            self.assertEqual(len(queued), 1)
            self.assertEqual(queued[0].action, PAYER_NOTICE_ACTION)
            self.assertEqual(queued[0].status, STATUS_PENDING)

            fake_bot = MagicMock()
            fake_bot.send_message = AsyncMock(
                return_value=SimpleNamespace(message_id=99, chat=SimpleNamespace(id=8112))
            )

            async def _bot_for(_shop_id: int | None):
                return fake_bot

            handled = await process_notice_batch(
                session,
                lambda notice: deliver_notice(session, _bot_for, notice),
            )
            self.assertEqual(handled, 1)
            await session.refresh(queued[0])
            self.assertEqual(queued[0].status, STATUS_SENT)
            fake_bot.send_message.assert_awaited_once()

    async def test_financial_admin_notices_are_not_auto_cleared_on_next_interaction(self) -> None:
        from app.services.notifications import _clear_on_next_interaction

        bot = MagicMock()
        sent = [SimpleNamespace(message_id=1, chat=SimpleNamespace(id=100))]
        with patch("app.services.notifications.remember_for_cleanup") as remember:
            _clear_on_next_interaction(bot, "notify_new_subscription", sent, True)
            _clear_on_next_interaction(bot, "notify_wallet_topup", sent, True)
            _clear_on_next_interaction(bot, "notify_auto_approve", sent, True)
            remember.assert_not_called()
            _clear_on_next_interaction(bot, "notify_new_member", sent, True)
            remember.assert_called_once()

    async def test_bulk_order_approve_unpaid_order_unpacks_tuple_and_notifies(self) -> None:
        from app.services.table_bulk import bulk_order_action

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8113, username="unpaid", full_name="Unpaid", referral_code="up13", role=Role.USER.value
            )
            session.add(user)
            await session.flush()
            order = Order(user_id=user.id, amount=25_000, status=OrderStatus.AWAITING_RECEIPT.value)
            session.add(order)
            await session.commit()
            oid = int(order.id)

        fake_payment = Payment(id=999, user_id=int(user.id), order_id=oid, amount=25_000)

        async def _fake_manual_fulfill(_session, ord_row, note="", attempt=None):
            ord_row.status = OrderStatus.DELIVERED.value
            return ord_row, fake_payment

        notify_mock = AsyncMock()
        staff = {"role": "admin", "username": "root"}
        with (
            patch("app.services.orders.manual_fulfill_unpaid_order", AsyncMock(side_effect=_fake_manual_fulfill)),
            patch("app.services.payment_settlement.notify_after_settlement", notify_mock),
        ):
            async with self.Session() as session:
                ok, fail = await bulk_order_action(session, staff, [oid], "approve")

        self.assertEqual((ok, fail), (1, 0))
        notify_mock.assert_awaited_once()
        self.assertIs(notify_mock.await_args.args[1], fake_payment)

    async def test_dump_payload_dict_keeps_valid_json_when_oversized(self) -> None:
        from app.services.payment_settlement import _dump_payload_dict

        huge = {
            "raw_blob": "x" * 5000,
            "verify": {"reference": "REF-1"},
            "poll_errors": 3,
            "poll_error_alerted": False,
        }
        dumped = _dump_payload_dict(huge)
        parsed = json.loads(dumped)
        self.assertLessEqual(len(dumped), 4000)
        self.assertEqual(parsed["poll_errors"], 3)
        self.assertEqual(parsed["verify"]["reference"], "REF-1")
        self.assertNotIn("raw_blob", parsed)

    async def test_notify_payer_retry_enqueue_does_not_commit_caller_transaction(self) -> None:
        from app.db.models import CustomerNotice
        from app.services.payer_notify import notify_payer

        async with self.Session() as session:
            user = BotUser(
                telegram_id=8114, username="iso", full_name="Original Name", referral_code="iso14", role=Role.USER.value
            )
            session.add(user)
            await session.commit()
            uid = int(user.id)

        with patch(
            "app.services.reseller_bots.open_notify_bot_for_user",
            AsyncMock(side_effect=ShopBotUnavailable("bot offline")),
        ):
            async with self.Session() as session:
                u = await session.get(BotUser, uid)
                assert u is not None
                u.full_name = "Uncommitted Name"
                await session.flush()
                ok = await notify_payer(session, uid, title="❌ پرداخت رد شد", body="متن", shop_id=None)
                self.assertFalse(ok)
                await session.rollback()

        async with self.Session() as session:
            u = await session.get(BotUser, uid)
            assert u is not None
            # Caller's uncommitted change was rolled back, NOT committed by notify_payer.
            self.assertEqual(u.full_name, "Original Name")
            # Yet the durable retry notice was persisted in its isolated session.
            queued = (await session.scalars(select(CustomerNotice).where(CustomerNotice.bot_user_id == uid))).all()
            self.assertEqual(len(queued), 1)
