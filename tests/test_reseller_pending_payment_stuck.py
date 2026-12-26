"""Stuck reseller apply: pending_payment invisible to admin + blocks re-apply."""

from __future__ import annotations

import ast
import inspect
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[1]


class SourceContractTests(unittest.TestCase):
    def test_admin_list_includes_pending_payment(self):
        src = (ROOT / "app/bot/handlers/admin.py").read_text(encoding="utf-8")
        chunk = src.split("async def adm_resapp_list", 1)[1].split(
            "async def adm_resapp_view", 1
        )[0]
        self.assertIn("list_open_applications", chunk)
        self.assertIn("release_stale_pending_payment_apps", chunk)
        self.assertIn("PENDING_PAYMENT", chunk)
        self.assertNotIn(
            "status=ResellerApplicationStatus.AWAITING_APPROVAL.value",
            chunk,
        )

    def test_web_reject_available_for_pending_payment(self):
        html = (ROOT / "app/web/templates/reseller_applications.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("pending_payment", html)
        self.assertIn("pending_payment'%}reject", html.replace(" ", ""))
        self.assertIn("رد / لغو", html)

    def test_order_cancel_closes_reseller_app(self):
        src = (ROOT / "app/services/orders.py").read_text(encoding="utf-8")
        self.assertIn("cancel_application_for_order", src)
        cancel_fn = src.split("async def cancel_order", 1)[1].split(
            "async def reject_order", 1
        )[0]
        self.assertIn("release_unpaid_order_holds", cancel_fn)
        holds = src.split("async def release_unpaid_order_holds", 1)[1].split("async def attach_receipt", 1)[0]
        self.assertIn("cancel_application_for_order", holds)
        purge = (ROOT / "app/services/order_purge.py").read_text(encoding="utf-8")
        self.assertIn("release_unpaid_order_holds", purge)

    def test_reseller_app_review_can_hide_approve(self):
        src = (ROOT / "app/bot/keyboards.py").read_text(encoding="utf-8")
        self.assertIn("allow_approve: bool = True", src)
        tree = ast.parse(src)
        found = False
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "reseller_app_review":
                kw = [a.arg for a in node.args.kwonlyargs]
                self.assertIn("allow_approve", kw)
                found = True
        self.assertTrue(found)


class ReleaseStaleAppsTests(unittest.IsolatedAsyncioTestCase):
    async def test_release_stale_cancels_orphan_pending_payment(self):
        from app.db.models import OrderStatus, ResellerApplicationStatus
        from app.services.resellers import release_stale_pending_payment_apps

        app = MagicMock()
        app.order_id = 9
        app.status = ResellerApplicationStatus.PENDING_PAYMENT.value
        app.admin_note = None

        order = MagicMock(id=9)
        order.status = OrderStatus.CANCELLED.value

        session = AsyncMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [app]
        session.execute = AsyncMock(return_value=result)
        orders = MagicMock()
        orders.all.return_value = [order]
        session.scalars = AsyncMock(return_value=orders)
        session.flush = AsyncMock()

        n = await release_stale_pending_payment_apps(session, user_id=1)
        self.assertEqual(n, 1)
        self.assertEqual(app.status, ResellerApplicationStatus.CANCELLED.value)
        session.flush.assert_awaited()

    async def test_release_keeps_live_pending_order(self):
        from app.db.models import OrderStatus, ResellerApplicationStatus
        from app.services.resellers import release_stale_pending_payment_apps

        app = MagicMock()
        app.order_id = 9
        app.status = ResellerApplicationStatus.PENDING_PAYMENT.value
        app.admin_note = None

        order = MagicMock(id=9)
        order.status = OrderStatus.PENDING.value

        session = AsyncMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [app]
        session.execute = AsyncMock(return_value=result)
        orders = MagicMock()
        orders.all.return_value = [order]
        session.scalars = AsyncMock(return_value=orders)
        session.flush = AsyncMock()

        n = await release_stale_pending_payment_apps(session, user_id=1)
        self.assertEqual(n, 0)
        self.assertEqual(app.status, ResellerApplicationStatus.PENDING_PAYMENT.value)
        session.flush.assert_not_awaited()

    async def test_cancel_application_for_order(self):
        from app.db.models import ResellerApplicationStatus
        from app.services.resellers import cancel_application_for_order

        order = MagicMock()
        order.note = "reseller_app:42"
        app = MagicMock()
        app.status = ResellerApplicationStatus.PENDING_PAYMENT.value
        app.admin_note = None

        session = AsyncMock()
        session.get = AsyncMock(return_value=app)
        session.flush = AsyncMock()

        out = await cancel_application_for_order(session, order, reason="test")
        self.assertIs(out, app)
        self.assertEqual(app.status, ResellerApplicationStatus.CANCELLED.value)


class BulkRejectPendingPaymentTests(unittest.IsolatedAsyncioTestCase):
    async def _bulk(self, status: str, action: str) -> tuple[tuple[int, int], AsyncMock, AsyncMock]:
        from unittest.mock import patch

        from app.services import table_bulk_ext

        app = MagicMock(id=1, user_id=11, status=status)
        bot = MagicMock()
        bot.session = MagicMock(close=AsyncMock())
        approve, reject = AsyncMock(return_value={}), AsyncMock()
        with (
            patch("app.services.resellers.get_application", AsyncMock(return_value=app)),
            patch("app.services.resellers.get_reseller_panel_base_url", AsyncMock(return_value="https://p.test")),
            patch("app.services.resellers.approve_application", approve),
            patch("app.services.resellers.reject_application", reject),
            patch.object(table_bulk_ext, "open_platform_notify_bot", MagicMock(return_value=bot)),
            patch.object(table_bulk_ext, "tell_applicant_approved", AsyncMock(return_value=True)),
            patch.object(table_bulk_ext, "tell_applicant_rejected", AsyncMock(return_value=True)),
            patch.object(table_bulk_ext, "remove_review_cards", AsyncMock(return_value=set())),
        ):
            counts = await table_bulk_ext.bulk_reseller_app_action(MagicMock(), {}, [1], action)
        return counts, approve, reject

    async def test_bulk_rejects_an_application_still_waiting_for_payment(self):
        counts, _approve, reject = await self._bulk("pending_payment", "reject")
        self.assertEqual(counts, (1, 0))
        reject.assert_awaited_once()

    async def test_bulk_does_not_approve_an_unpaid_application(self):
        counts, approve, _reject = await self._bulk("pending_payment", "approve")
        self.assertEqual(counts, (0, 1))
        approve.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
