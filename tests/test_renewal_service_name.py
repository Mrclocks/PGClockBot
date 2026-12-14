"""A renewal report names the renewed service, so a customer's several services are not confused."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import customer_orders as customer_orders_bot
from app.db.models import Base, BotUser, Order, Payment, Plan, UserService
from app.services.customer_orders import get_customer_order, list_customer_orders
from app.services.notifications import (
    notify_auto_recovery_closed,
    notify_new_subscription,
    notify_pending_approval,
)
from app.services.order_target_service import renewal_service_labels
from app.services.stuck_order_resolution import describe_stuck_orders
from tests.postgres_support import add_rows, scoped_async_engine

CUSTOMER = 1
OTHER_CUSTOMER = 4
SHOP = 2


def _renewal(order_id: int, service_id: int, *, note_id: int | None = None, **extra) -> Order:
    fields = {"user_id": CUSTOMER, "plan_id": 3, "amount": 160_000, "status": "delivered", "payment_method": "card"}
    fields.update(extra)
    return Order(id=order_id, note=f"renew:{note_id or service_id}", service_id=service_id, **fields)


class RenewalServiceNameCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        await add_rows(self.session, [
            BotUser(id=CUSTOMER, telegram_id=91001, referral_code="c1", full_name="Sara"),
            BotUser(id=SHOP, telegram_id=91002, referral_code="s2", role="reseller"),
            BotUser(id=OTHER_CUSTOMER, telegram_id=91004, referral_code="c4"),
            Plan(id=3, name="30 روزه", price=160_000),
            UserService(id=5, bot_user_id=CUSTOMER, plan_id=3, pg_username="test"),
            UserService(id=6, bot_user_id=CUSTOMER, plan_id=3, pg_username="main_account"),
            UserService(id=7, bot_user_id=OTHER_CUSTOMER, plan_id=3, pg_username="someone_else"),
            UserService(id=8, bot_user_id=CUSTOMER, plan_id=3, pg_username="<b>x</b>"),
            UserService(id=9, bot_user_id=CUSTOMER, plan_id=3, pg_username="shop_side", shop_id=SHOP),
            _renewal(40, 5),
            _renewal(41, 7),
            _renewal(42, 6, note_id=5),
            _renewal(43, 8),
            _renewal(44, 9),
            _renewal(45, 5, status="awaiting_approval"),
            Order(id=46, user_id=CUSTOMER, plan_id=3, amount=160_000, status="delivered", payment_method="card"),
            Payment(id=70, order_id=45, user_id=CUSTOMER, amount=160_000, status="pending", receipt_file_id="r"),
        ])
        await self.session.commit()
        self.dispatch = AsyncMock(return_value=1)
        self.patches = [
            patch("app.services.notifications._dispatch_dual_notify", self.dispatch),
            patch(
                "app.services.notifications.get_settings",
                return_value=SimpleNamespace(currency="تومان", admin_ids=[]),
            ),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        await self.session.close()
        await self.engine.dispose()

    def sent_text(self) -> str:
        return self.dispatch.await_args.args[3]

    async def delivered_notice(self, order_id: int) -> str:
        order = await self.session.get(Order, order_id)
        await notify_new_subscription(None, self.session, order=order, user_tg_id=None, plan_name="30 روزه")
        return self.sent_text()


class StaffNoticeTests(RenewalServiceNameCase):
    async def test_delivered_renewal_names_the_renewed_service_not_the_others(self) -> None:
        text = await self.delivered_notice(40)
        self.assertIn("سرویس", text)
        self.assertIn("test", text)
        self.assertNotIn("main_account", text)

    async def test_another_customers_service_is_shown_only_by_id(self) -> None:
        text = await self.delivered_notice(41)
        self.assertNotIn("someone_else", text)
        self.assertIn("#7", text)

    async def test_another_shops_service_is_shown_only_by_id(self) -> None:
        text = await self.delivered_notice(44)
        self.assertNotIn("shop_side", text)
        self.assertIn("#9", text)

    async def test_note_that_disagrees_with_the_order_names_no_service(self) -> None:
        text = await self.delivered_notice(42)
        self.assertNotIn("test", text)
        self.assertNotIn("main_account", text)
        self.assertNotIn("🔗", text)

    async def test_hostile_service_name_is_escaped(self) -> None:
        text = await self.delivered_notice(43)
        self.assertNotIn("<b>x</b>", text)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)

    async def test_new_purchase_has_no_service_row(self) -> None:
        text = await self.delivered_notice(46)
        self.assertNotIn("🔗", text)

    async def test_receipt_waiting_for_review_names_the_renewed_service(self) -> None:
        payment = await self.session.get(Payment, 70)
        await notify_pending_approval(None, self.session, payment, None)
        text = self.sent_text()
        self.assertIn("<b>نوع:</b> تمدید اشتراک", text)
        self.assertIn("<b>سرویس:</b> test", text)
        self.assertNotIn("main_account", text)

    async def test_stopped_auto_delivery_names_the_renewed_service(self) -> None:
        order = await self.session.get(Order, 40)
        await notify_auto_recovery_closed(None, self.session, order=order, refunded=None, reason="panel down")
        self.assertIn("test", self.sent_text())


class StuckOrderTests(RenewalServiceNameCase):
    async def test_stuck_renewal_reason_carries_its_service(self) -> None:
        orders = [await self.session.get(Order, oid) for oid in (40, 41, 46)]
        reasons = await describe_stuck_orders(self.session, orders)
        self.assertEqual(reasons[40].service, "test")
        self.assertEqual(reasons[41].service, "#7")
        self.assertIsNone(reasons[46].service)

    async def test_labels_for_a_page_cost_one_query(self) -> None:
        orders = [await self.session.get(Order, oid) for oid in (40, 41, 43, 44, 46)]
        statements: list[str] = []
        event.listen(self.engine.sync_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        labels = await renewal_service_labels(self.session, orders)
        self.assertEqual(len(statements), 1)
        self.assertEqual(labels, {40: "test", 41: "#7", 43: "<b>x</b>", 44: "#9"})


class CustomerOrderTests(RenewalServiceNameCase):
    async def test_customer_list_names_each_renewed_service(self) -> None:
        items, _ = await list_customer_orders(self.session, CUSTOMER, shop_id=None, limit=20)
        by_id = {item.order_id: item for item in items}
        self.assertEqual(by_id[40].service_name, "test")
        self.assertEqual(by_id[41].service_name, "#7")
        self.assertIsNone(by_id[46].service_name)
        self.assertIn("test", customer_orders_bot._line(by_id[40]))

    async def test_customer_order_card_shows_the_service_escaped(self) -> None:
        item = await get_customer_order(self.session, CUSTOMER, 43, shop_id=None)
        self.assertEqual(item.service_name, "<b>x</b>")
        callback = AsyncMock()
        callback.data = "myord:v:43"
        callback.message = AsyncMock()
        with patch.object(customer_orders_bot, "safe_edit_text", AsyncMock()) as edit:
            await customer_orders_bot.order_card(callback, self.session, SimpleNamespace(id=CUSTOMER))
        text = edit.await_args.args[1]
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertNotIn("<b>x</b>", text)


if __name__ == "__main__":
    unittest.main()
