"""A Mini App purchase that arrives more than once is made, paid and delivered once."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, update

from app.db.models import BotUser, Order, OrderStatus, Payment, ShopWallet
from app.services.orders import DeliveryOutcomeUnknown
from app.services.purchase_requests import CLOSED, IN_PROGRESS, INVALID_KEY
from app.services.users import clear_settings_cache, set_setting
from app.services.wallet import credit_wallet
from tests.postgres_support import scoped_sync_engine
from tests.test_miniapp_shop_purchase import OTHER_SHOP_PLAN, SHOP_PLAN, SHOP_TRIAL, ShopPurchaseFixture
from tests.test_miniapp_shop_readonly import KEY, SHOP
from tests.test_miniapp_shop_scope import SHOP_TOKEN, signed

PURCHASE = "a1" * 16
NEXT_PURCHASE = "b2" * 16
OTHER_CUSTOMER = 1011
ROOT = Path(__file__).resolve().parents[1]


class PurchaseKeyTests(ShopPurchaseFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()

        async def deliver(session, order, *_args, **_kwargs):
            await asyncio.sleep(0.05)
            order.status = OrderStatus.DELIVERED.value
            await session.commit()
            return order

        self.delivered.side_effect = deliver
        async with self.Session() as session:
            session.add(BotUser(id=11, telegram_id=OTHER_CUSTOMER, referral_code="c11", role="user", reseller_id=SHOP))
            await session.commit()
            for user_id, amount in ((10, 13_000), (11, 20_000)):
                await credit_wallet(session, await session.get(BotUser, user_id), amount, reason="test", shop_id=SHOP)

    async def buy(self, key: object = PURCHASE, *, plan_id: int = SHOP_PLAN, price: int | None = 5_000):
        return await self.post("/api/mini/buy", {"plan_id": plan_id, "price": price, "request_key": key})

    async def buy_as_other(self, key: str):
        headers = {"X-Telegram-Init-Data": signed(SHOP_TOKEN, OTHER_CUSTOMER), "X-Mini-Shop": KEY}
        return await self.client.post(
            "/api/mini/buy", json={"plan_id": SHOP_PLAN, "price": 5_000, "request_key": key}, headers=headers
        )

    async def made(self) -> tuple[int, int, int]:
        """Orders, approved payments and what is left in the customer's shop purse."""
        async with self.Session() as session:
            return (
                int(await session.scalar(select(func.count()).select_from(Order)) or 0),
                int(await session.scalar(
                    select(func.count()).select_from(Payment).where(Payment.status == "approved")
                ) or 0),
                int(await session.scalar(
                    select(ShopWallet.balance).where(ShopWallet.user_id == 10, ShopWallet.reseller_id == SHOP)
                ) or 0),
            )

    async def set_status(self, status: OrderStatus) -> None:
        async with self.Session() as session:
            await session.execute(update(Order).values(status=status.value))
            await session.commit()

    async def test_a_repeated_request_answers_with_the_order_it_already_made(self) -> None:
        answers = [await self.buy() for _ in range(3)]
        self.assertEqual([one.status_code for one in answers], [200] * 3, [one.text for one in answers])
        self.assertEqual(len({one.json()["order_id"] for one in answers}), 1)
        self.assertEqual([one.json()["repeated"] for one in answers], [False, True, True])
        self.assertEqual(await self.made(), (1, 1, 15_000))
        self.delivered.assert_awaited_once()

    async def test_three_requests_at_once_buy_once(self) -> None:
        answers = await asyncio.gather(*(self.buy() for _ in range(3)))
        self.assertIn(200, [one.status_code for one in answers], [one.text for one in answers])
        self.assertLessEqual({one.status_code for one in answers}, {200, 409}, [one.text for one in answers])
        self.assertEqual(await self.made(), (1, 1, 15_000))
        self.delivered.assert_awaited_once()

    async def test_a_repeat_works_after_the_purse_was_emptied_and_the_plan_was_closed(self) -> None:
        first = await self.buy()
        async with self.Session() as session:
            await session.execute(update(ShopWallet).values(balance=0))
            await session.execute(sa.text("UPDATE plans SET is_active = false"))
            await session.commit()
        again = await self.buy()
        self.assertEqual((again.status_code, again.json()["order_id"]), (200, first.json()["order_id"]))

    async def test_a_repeat_is_answered_after_the_rules_of_a_new_purchase_changed(self) -> None:
        first = await self.buy()
        async with self.Session() as session:
            await set_setting(session, "pay_wallet_enabled", "0", reseller_id=SHOP)
        clear_settings_cache()
        again = await self.buy()
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["order_id"], first.json()["order_id"])
        self.assertEqual((await self.buy(NEXT_PURCHASE)).status_code, 403)

    async def test_another_key_is_another_purchase(self) -> None:
        await self.buy()
        await self.buy(NEXT_PURCHASE)
        self.assertEqual(await self.made(), (2, 2, 10_000))

    async def test_a_page_opened_before_keys_existed_still_buys(self) -> None:
        for _ in range(2):
            self.assertEqual((await self.buy(None)).status_code, 200)
        self.assertEqual(await self.made(), (2, 2, 10_000))

    async def test_another_customers_key_finds_nothing_of_theirs(self) -> None:
        mine = await self.buy()
        theirs = await self.buy_as_other(PURCHASE)
        self.assertEqual(theirs.status_code, 200, theirs.text)
        self.assertNotEqual(theirs.json()["order_id"], mine.json()["order_id"])
        async with self.Session() as session:
            buyers = set(await session.scalars(select(Order.user_id)))
        self.assertEqual(buyers, {10, 11})

    async def test_a_key_belongs_to_one_plan(self) -> None:
        await self.buy()
        for plan_id in (SHOP_TRIAL, OTHER_SHOP_PLAN):
            answer = await self.buy(plan_id=plan_id, price=None)
            self.assertEqual((answer.status_code, answer.json()["detail"]), (400, INVALID_KEY))
        self.assertEqual((await self.made())[0], 1)

    async def test_a_malformed_key_is_refused(self) -> None:
        for key in ("", "short", "z" * 32, "a" * 33, 5, True, ["a"], {"a": 1}):
            with self.subTest(key=key):
                self.assertEqual((await self.buy(key)).status_code, 400)
        self.assertEqual((await self.made())[0], 0)

    async def test_a_purchase_being_delivered_is_neither_repeated_nor_refused_for_good(self) -> None:
        await self.buy()
        for status in (OrderStatus.PAID, OrderStatus.DELIVERING):
            await self.set_status(status)
            answer = await self.buy()
            self.assertEqual((answer.status_code, answer.json()["detail"]), (409, IN_PROGRESS))
        self.delivered.assert_awaited_once()

    async def test_a_closed_order_asks_for_a_new_purchase(self) -> None:
        await self.buy()
        await self.set_status(OrderStatus.CANCELLED)
        answer = await self.buy()
        self.assertEqual((answer.status_code, answer.json()["detail"]), (400, CLOSED))

    async def test_a_refunded_failure_is_tried_again_on_the_same_order(self) -> None:
        works = self.delivered.side_effect
        self.delivered.side_effect = ValueError("پنل نساخت")
        self.assertEqual((await self.buy()).status_code, 400)
        self.assertEqual(await self.made(), (1, 0, 20_000))
        self.delivered.side_effect = works
        self.assertEqual((await self.buy()).status_code, 200)
        self.assertEqual(await self.made(), (1, 1, 15_000))

    async def test_an_unknown_delivery_keeps_the_key_so_nothing_is_bought_twice(self) -> None:
        async def lost(_session, _order, *, attempt=None, **_kwargs):
            attempt.panel_may_hold_account = True
            raise RuntimeError("the panel's answer was lost")

        self.delivered.side_effect = lost
        first = await self.buy()
        self.assertEqual((first.status_code, first.json()["detail"]), (409, str(DeliveryOutcomeUnknown())))
        self.assertEqual((await self.buy()).status_code, 409)
        self.assertEqual(await self.made(), (1, 1, 15_000))

    async def test_a_repeated_trial_is_the_same_trial_and_told_once(self) -> None:
        with patch("app.api.miniapp_pages.notify_trial_claimed_outside_bot", AsyncMock()) as told:
            answers = [await self.buy(plan_id=SHOP_TRIAL, price=0) for _ in range(2)]
        self.assertEqual([one.status_code for one in answers], [200, 200], [one.text for one in answers])
        self.assertEqual(len({one.json()["order_id"] for one in answers}), 1)
        told.assert_awaited_once()

    async def test_a_closed_shop_answers_no_repeat(self) -> None:
        await self.buy()
        async with self.Session() as session:
            await set_setting(session, "shop_maintenance_enabled", "1", reseller_id=SHOP)
        clear_settings_cache()
        self.assertEqual((await self.buy()).status_code, 403)


class PurchaseKeyMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "purchase_key", ROOT / "alembic/versions/0206_purchase_request_key.py"
        )
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.engine = scoped_sync_engine()
        self.addCleanup(self.engine.dispose)

    def run_step(self, *, down: bool = False) -> None:
        with self.engine.connect() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context), context.begin_transaction():
                (self.migration.downgrade if down else self.migration.upgrade)()

    def test_a_filled_database_keeps_its_orders_up_twice_and_down(self) -> None:
        self.run_step()
        with self.engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE orders (id SERIAL PRIMARY KEY, user_id INTEGER)"))
            conn.execute(sa.text("INSERT INTO orders (user_id) VALUES (1), (1), (2)"))
        self.run_step()
        self.run_step()
        with self.engine.begin() as conn:
            conn.execute(sa.text("UPDATE orders SET purchase_request_key = 'k' WHERE id IN (1, 3)"))
        with self.assertRaises(sa.exc.IntegrityError), self.engine.begin() as conn:
            conn.execute(sa.text("UPDATE orders SET purchase_request_key = 'k' WHERE id = 2"))
        self.run_step(down=True)
        self.run_step(down=True)
        with self.engine.connect() as conn:
            self.assertEqual({one["name"] for one in sa.inspect(conn).get_columns("orders")}, {"id", "user_id"})
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM orders")), 3)


# The inherited shop purchase tests run in their own module.
del ShopPurchaseFixture

if __name__ == "__main__":
    unittest.main()
