"""Inactive shop grants, free-delivery revert, refused subscription links and wallet-pay refunds."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


class InactiveResellerGrantGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_inactive_reseller_without_web_still_blocks_grant(self):
        from app.services.pg_staff_access import conflict_message_for_new_grant

        reseller = SimpleNamespace(
            id=1,
            user_id=10,
            web_username=None,
            web_password_hash=None,
            is_active=False,
            setup_completed_at=None,
            pg_admin_username="pg_inactive",
        )
        with (
            patch(
                "app.services.pg_staff_access.access_by_pg_username",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "app.services.pg_staff_access.reseller_by_pg_username",
                new=AsyncMock(return_value=reseller),
            ),
            patch(
                "app.services.pg_staff_access.load_web_admin",
                return_value={"username": "owner"},
            ),
            patch(
                "app.services.resellers.setup_is_complete",
                return_value=False,
            ),
        ):
            msg = await conflict_message_for_new_grant(AsyncMock(), "pg_inactive")
        self.assertIsNotNone(msg)
        self.assertIn("نماینده", msg)







class FreeDeliveryRevertTests(unittest.TestCase):
    def test_shop_reverts_free_order_when_delivery_fails_before_the_panel(self):
        import asyncio

        from app.bot.handlers import shop

        order = SimpleNamespace(id=7)
        revert = AsyncMock()
        with patch.object(shop, "mark_order_free_paid", AsyncMock()), patch.object(
            shop, "deliver_order", AsyncMock(side_effect=RuntimeError("panel not configured"))
        ), patch("app.services.orders.revert_failed_free_delivery", revert):
            delivered, text = asyncio.run(
                shop._deliver_free_order(MagicMock(), MagicMock(), SimpleNamespace(id=1), order)
            )
        self.assertIsNone(delivered)
        self.assertIn("خطا در تحویل", text)
        revert.assert_awaited_once()



class SubLinkClaimTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_answers_a_refused_link_with_the_services_message_and_adds_nothing(self):
        # The ownership checks (token bound to another customer, other shop, rate limit) live in
        # services.service_import and are tested in tests/test_service_import.py.
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        from app.bot.handlers import start
        from app.services.service_import import GENERIC_REFUSAL, ServiceImportError

        message = AsyncMock()
        refuse = AsyncMock(side_effect=ServiceImportError(GENERIC_REFUSAL))
        with (
            patch.object(start, "get_all_settings", AsyncMock(return_value={})),
            patch.object(start, "render_home", AsyncMock()),
            patch("app.services.service_import.import_existing_service", refuse),
        ):
            await start._link_subscription(message, AsyncMock(), SimpleNamespace(id=1), "some-token")
        message.answer.assert_awaited_once_with(GENERIC_REFUSAL)


class SchedulerPanelOnlyTests(unittest.TestCase):
    def test_telegram_jobs_attach_only_when_bot_online(self):
        """``app.main.main()`` starts the bot and the scheduler together and cannot be run from a test."""
        src = Path("app/main.py").read_text(encoding="utf-8")
        # Jobs that send notifications require a connected bot.
        self.assertIn("start_scheduler(bot)", src)
        idx_me = src.find("await bot.get_me()")
        idx_sched = src.find("start_scheduler(bot)")
        self.assertGreater(idx_sched, idx_me)





class PayWithWalletRefundPaymentTests(unittest.IsolatedAsyncioTestCase):
    async def test_delivery_failure_rejects_wallet_payment(self):
        from app.db.models import OrderStatus, PaymentStatus
        from app.services.orders import pay_with_wallet

        order = MagicMock()
        order.id = 7
        order.user_id = 3
        order.amount = 1000
        order.status = OrderStatus.PENDING.value
        order.note = None
        order.service_id = None
        order.plan_id = None

        payment_holder: dict = {}

        user = MagicMock()
        user.id = 3

        claim_result = SimpleNamespace(rowcount=1)
        session = AsyncMock()
        session.add = MagicMock(side_effect=lambda obj: payment_holder.setdefault("p", obj))
        session.commit = AsyncMock()

        async def _refresh(obj):
            if obj is order:
                order.status = OrderStatus.PAID.value

        session.refresh = AsyncMock(side_effect=_refresh)
        session.get = AsyncMock(return_value=None)
        session.execute = AsyncMock(return_value=claim_result)
        session.no_autoflush = MagicMock()
        session.no_autoflush.__enter__ = MagicMock(return_value=session)
        session.no_autoflush.__exit__ = MagicMock(return_value=False)

        with (
            patch("app.services.orders.debit_wallet", new=AsyncMock()),
            patch(
                "app.services.orders.credit_wallet",
                new=AsyncMock(),
            ) as credit,
            patch(
                "app.services.orders.deliver_order",
                new=AsyncMock(side_effect=RuntimeError("pg down")),
            ),
            patch(
                "app.services.orders.Payment",
                side_effect=lambda **kw: SimpleNamespace(**kw, review_note=None),
            ),
        ):
            with self.assertRaises(RuntimeError):
                await pay_with_wallet(session, order, user)

        self.assertEqual(order.status, OrderStatus.PENDING.value)
        self.assertTrue(credit.await_count >= 1)
        p = payment_holder.get("p")
        self.assertIsNotNone(p)
        self.assertEqual(p.status, PaymentStatus.REJECTED.value)


if __name__ == "__main__":
    unittest.main()
