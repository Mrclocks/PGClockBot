"""The lucky wheel's daily free spins reach every customer, once a day and in full, in each shop on its own."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import timedelta
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.db.models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base
from app.db.models import BotUser, LuckyWheelUserState, Role
from app.services.lucky_wheel import (
    _get_or_create_state,
    _refresh_day_counters,
    _utc_now,
    get_user_wheel_status,
    spin,
    upsert_prize,
    waiting_free_spins,
)
from app.services.users import reset_shop_reseller_id, set_setting, set_shop_reseller_id
from tests.postgres_support import add_shop_users, scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
SHOP, OTHER_SHOP = 71, 72
FREE = "lucky_wheel_free_spins_daily"


class DailyFreeSpinTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            # No points at all: such a customer can only spin for free.
            customer = BotUser(telegram_id=9401, role=Role.USER.value, referral_code="FREE1", wallet_balance=0,
                               points_balance=0)
            session.add(customer)
            await session.commit()
            self.customer_id = int(customer.id)
        await self.open_wheel(None, free=1)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def open_wheel(self, shop: int | None, *, free: int) -> None:
        async with self.Session() as session:
            for key, value in {"loyalty_enabled": "1", "lucky_wheel_enabled": "1", "lucky_wheel_spin_cost_points": "100",
                               "lucky_wheel_daily_limit": "0", FREE: str(free)}.items():
                await set_setting(session, key, value, reseller_id=shop)
            await upsert_prize(session, reseller_id=shop, label="پوچ", prize_type="none", prize_value=0, weight=1)
            await session.commit()

    async def allow(self, free: int) -> None:
        async with self.Session() as session:
            await set_setting(session, FREE, str(free), reseller_id=None)
            await session.commit()

    async def left(self, shop: int | None = None, *, daily: int = 1) -> int:
        """What the wheel shows; the badge on the home screen must say the same."""
        async with self.Session() as session:
            shown = (await get_user_wheel_status(session, await session.get(BotUser, self.customer_id))).free_spins_left
            self.assertEqual(await waiting_free_spins(session, self.customer_id, shop_id=shop, free_spins_daily=daily), shown)
        return shown

    async def turn(self, key: str) -> bool:
        async with self.Session() as session:
            return (await spin(session, await session.get(BotUser, self.customer_id), idempotency_key=key)).used_free_spin

    async def test_a_customer_without_points_spins_for_free_the_first_time_they_come(self) -> None:
        self.assertEqual(await self.left(), 1)
        self.assertTrue(await self.turn("first"))
        self.assertEqual(await self.left(), 0)
        with self.assertRaisesRegex(ValueError, "امتیاز کافی نیست"):
            await self.turn("second")

    async def test_an_allowance_turned_on_during_the_day_reaches_a_customer_who_already_came(self) -> None:
        await self.allow(0)
        async with self.Session() as session:
            state = await _get_or_create_state(session, await session.get(BotUser, self.customer_id))
            _refresh_day_counters(state, free_spins_daily=0)
            await session.commit()
        self.assertEqual(await self.left(daily=0), 0)
        await self.allow(1)
        self.assertEqual(await self.left(), 1)
        self.assertTrue(await self.turn("after"))

    async def test_changing_the_allowance_gives_only_what_it_was_raised_by(self) -> None:
        await self.turn("one")
        for daily, expected in ((0, 0), (1, 0), (3, 2)):
            await self.allow(daily)
            self.assertEqual(await self.left(daily=daily), expected, f"allowance {daily}")
        await self.turn("two")
        self.assertEqual(await self.left(daily=3), 1)

    async def test_a_new_day_gives_the_allowance_again_and_unused_spins_do_not_pile_up(self) -> None:
        for balance in (0, 1):
            async with self.Session() as session:
                state = await _get_or_create_state(session, await session.get(BotUser, self.customer_id))
                state.spins_day = (_utc_now() - timedelta(days=1)).strftime("%Y-%m-%d")
                state.free_spins_balance, state.free_spins_granted = balance, 1
                await session.commit()
            self.assertEqual(await self.left(), 1)

    async def test_each_shop_gives_its_own_free_spins(self) -> None:
        await self.open_wheel(SHOP, free=2)
        await self.turn("platform")
        for shop, daily in ((SHOP, 2), (OTHER_SHOP, 0)):
            token = set_shop_reseller_id(shop)
            try:
                self.assertEqual(await self.left(shop, daily=daily), daily)
                if daily:
                    self.assertTrue(await self.turn("shop"))
                    self.assertEqual(await self.left(shop, daily=daily), daily - 1)
            finally:
                reset_shop_reseller_id(token)
        self.assertEqual(await self.left(), 0, "a spin in a shop leaves the platform's alone")

    async def test_looking_at_the_wheel_writes_nothing(self) -> None:
        async with self.Session() as session:
            await get_user_wheel_status(session, await session.get(BotUser, self.customer_id))
            await session.commit()
            self.assertEqual(await session.scalar(select(func.count()).select_from(LuckyWheelUserState)), 0)


class FreeSpinsGrantedMigrationTests(unittest.TestCase):
    def test_today_counts_what_was_given_and_the_upgrade_runs_twice(self) -> None:
        spec = importlib.util.spec_from_file_location("wheel_granted", ROOT / "alembic/versions/0219_wheel_free_spins_granted.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        rows = text("SELECT free_spins_granted FROM lucky_wheel_user_state ORDER BY id")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE lucky_wheel_user_state (id SERIAL PRIMARY KEY, user_id INTEGER, reseller_id INTEGER, "
                              "free_spins_balance INTEGER, spins_day VARCHAR(10))"))
            conn.execute(text("CREATE TABLE lucky_wheel_spins (user_id INTEGER, reseller_id INTEGER, used_free_spin BOOLEAN, "
                              "meta_json TEXT, created_at TIMESTAMPTZ DEFAULT now())"))
            today = "to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD')"
            # One left of two; never given any; the same customer in a shop; yesterday's row.
            conn.execute(text(f"INSERT INTO lucky_wheel_user_state (user_id, reseller_id, free_spins_balance, spins_day) VALUES "
                              f"(1, NULL, 1, {today}), (2, NULL, 0, {today}), (1, 7, 0, {today}), (3, NULL, 1, '2020-01-01')"))
            conn.execute(text("INSERT INTO lucky_wheel_spins (user_id, reseller_id, used_free_spin, meta_json) VALUES "
                              "(1, NULL, true, '{\"prize_id\"\\: 1}'), (1, NULL, true, '{\"bonus_spin\"\\: true}'), (2, NULL, false, NULL)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                self.assertEqual(list(conn.scalars(rows)), [2, 0, 0, 0])
                conn.execute(text("UPDATE lucky_wheel_user_state SET free_spins_granted = 5 WHERE id = 1"))
                migration.upgrade()
                self.assertEqual(list(conn.scalars(rows)), [5, 0, 0, 0], "a second run changes nothing")
                migration.downgrade()
                migration.downgrade()
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM lucky_wheel_user_state")), 4)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
