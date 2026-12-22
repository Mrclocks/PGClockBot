"""One reminder for an unpaid purchase: off by default, once per order, capped per customer, kept to its shop."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import timedelta
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text, update

from app.db.models import BotUser, CustomerNotice
from app.services.customer_action_notices import notice_markup_for, notice_text
from app.services.notice_links import opened_screen
from app.services.unpaid_order_reminder import remind_all_shops
from app.services.unpaid_order_settings import HOURS_KEY, WEEKLY_MAX_KEY, reminder_number
from app.services.unpaid_order_texts import UNPAID_ACTION
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import scoped_sync_engine
from tests.test_pending_order_expiry import CUSTOMER, NOW, SHOP_A, SHOP_B, ExpiryCase


class ReminderCase(ExpiryCase):
    async def remind_after(self, shop: int | None, hours: int, weekly_max: int = 2) -> None:
        async with self.Session() as session:
            await set_settings_bulk(
                session, {HOURS_KEY: str(hours), WEEKLY_MAX_KEY: str(weekly_max)}, reseller_id=shop
            )
        clear_settings_cache()

    async def run_reminder(self, *, later: timedelta = timedelta()) -> int:
        async with self.Session() as session:
            return await remind_all_shops(session, now=NOW + later)

    async def reminded(self) -> list[tuple[int | None, str]]:
        return [(row.shop_id, row.service_name) for row in await self.notices() if row.action == UNPAID_ACTION]


class ReminderTests(ReminderCase):
    async def test_nothing_is_sent_until_a_shop_switches_it_on(self) -> None:
        await self.order(hours_old=5)
        self.assertEqual(await self.run_reminder(), 0)
        self.assertEqual(await self.reminded(), [])

    async def test_an_order_is_reminded_once_after_the_chosen_hours(self) -> None:
        await self.remind_after(SHOP_A, 3)
        order_id = await self.order(hours_old=2)
        self.assertEqual(await self.run_reminder(), 0)
        for _ in range(2):
            await self.run_reminder(later=timedelta(hours=2))
        self.assertEqual(await self.reminded(), [(SHOP_A, f"#{order_id}")])

    async def test_two_runs_at_the_same_time_queue_one_reminder(self) -> None:
        await self.remind_after(SHOP_A, 3)
        await self.order(hours_old=4)
        counts = await asyncio.gather(self.run_reminder(), self.run_reminder())
        self.assertEqual(sorted(counts), [0, 1])
        self.assertEqual(len(await self.reminded()), 1)

    async def test_paid_rejected_or_moving_money_is_not_reminded(self) -> None:
        await self.remind_after(None, 3)
        for shop, extra in (
            (None, {"status": "awaiting_approval", "payment": {"receipt_file_id": "photo"}}),
            (None, {"status": "awaiting_receipt", "payment": {"method": "gateway"}}),
            (None, {"status": "delivered"}),
            (None, {"status": "rejected"}),
        ):
            await self.order(shop=shop, hours_old=4, **extra)
            self.assertEqual(await self.run_reminder(), 0, extra)

    async def test_only_the_newest_order_counts_and_an_old_one_stays_quiet(self) -> None:
        await self.remind_after(SHOP_A, 3)
        await self.order(hours_old=6)
        await self.order(hours_old=5, status="delivered")
        self.assertEqual(await self.run_reminder(), 0)
        await self.remind_after(SHOP_B, 3)
        await self.order(shop=SHOP_B, hours_old=200)
        self.assertEqual(await self.run_reminder(), 0)

    async def test_a_customer_gets_no_more_than_the_weekly_number(self) -> None:
        await self.remind_after(SHOP_A, 3, weekly_max=1)
        await self.order(hours_old=4)
        await self.run_reminder()
        await self.order(hours_old=3)
        self.assertEqual(await self.run_reminder(), 0)
        self.assertEqual(len(await self.reminded()), 1)

    async def test_each_shop_uses_its_own_switch(self) -> None:
        await self.remind_after(SHOP_B, 3)
        await self.order(shop=SHOP_A, hours_old=4)
        await self.order(shop=None, hours_old=4)
        shop_b = await self.order(shop=SHOP_B, hours_old=4)
        await self.run_reminder()
        self.assertEqual(await self.reminded(), [(SHOP_B, f"#{shop_b}")])

    async def test_a_blocked_customer_is_left_alone(self) -> None:
        await self.remind_after(SHOP_A, 3)
        await self.order(hours_old=4)
        async with self.Session() as session:
            await session.execute(update(BotUser).where(BotUser.id == CUSTOMER).values(is_blocked=True))
            await session.commit()
        self.assertEqual(await self.run_reminder(), 0)


class ReminderMessageTests(unittest.TestCase):
    def test_the_message_opens_the_customers_order(self) -> None:
        self.assertIn("<code>#42</code>", notice_text(UNPAID_ACTION, service_name="#42", reason=""))
        first = notice_markup_for(CustomerNotice(action=UNPAID_ACTION, service_name="#42")).inline_keyboard[0][0]
        self.assertEqual(opened_screen(first.callback_data), "myord:v:42")

    def test_saved_numbers_stay_inside_their_bounds(self) -> None:
        for raw, expected in (("500", 72), ("-3", 0), ("x", 0), ("", 0)):
            self.assertEqual(reminder_number({HOURS_KEY: raw}, HOURS_KEY), expected, raw)
        self.assertEqual(reminder_number({WEEKLY_MAX_KEY: "0"}, WEEKLY_MAX_KEY), 1)


class ReminderMigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_and_downgrade_keeps_the_orders(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0190_unpaid_order_reminder.py"
        spec = importlib.util.spec_from_file_location("unpaid_order_reminder_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE orders (id integer primary key)"))
                conn.execute(text("INSERT INTO orders VALUES (1)"))
                with Operations.context(MigrationContext.configure(conn)):
                    migration.upgrade()
                    migration.upgrade()
                    self.assertIn("unpaid_reminded_at", {c["name"] for c in inspect(conn).get_columns("orders")})
                    migration.downgrade()
                    migration.downgrade()
                self.assertEqual([c["name"] for c in inspect(conn).get_columns("orders")], ["id"])
                self.assertEqual(conn.execute(text("SELECT count(*) FROM orders")).scalar(), 1)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
