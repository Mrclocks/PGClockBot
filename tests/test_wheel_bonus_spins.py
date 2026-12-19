"""Spins won on the lucky wheel: usable past the daily cap and the wait, kept apart from daily free spins."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import timedelta
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.db.models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base
from app.db.models import BotUser, LuckyWheelUserState, Role
from app.services.lucky_wheel import (
    MAX_BONUS_SPINS,
    _utc_now,
    get_user_wheel_status,
    grant_bonus_spins,
    spin,
    upsert_prize,
)
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
FIRST = lambda n: 0  # noqa: E731  (always the first prize of the eligible pool)


class WheelBonusSpinTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _customer(self, session, telegram_id: int, *, points: int = 100) -> BotUser:
        user = BotUser(
            telegram_id=telegram_id, role=Role.USER.value, referral_code=f"BONUS{telegram_id}",
            wallet_balance=0, points_balance=points,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user

    async def _wheel(self, session, *, cost: int = 10, daily: int = 1, cooldown: int = 0,
                     free_daily: int = 0, min_wallet: int = 0) -> None:
        for key, value in {
            "loyalty_enabled": "1",
            "lucky_wheel_enabled": "1",
            "lucky_wheel_spin_cost_points": str(cost),
            "lucky_wheel_daily_limit": str(daily),
            "lucky_wheel_cooldown_seconds": str(cooldown),
            "lucky_wheel_free_spins_daily": str(free_daily),
            "lucky_wheel_min_wallet": str(min_wallet),
        }.items():
            await set_setting(session, key, value, reseller_id=None)

    async def _prizes(self, session, *, bonus_value: int = 1) -> None:
        await upsert_prize(session, reseller_id=None, label="دوباره بچرخان", prize_type="free_spin",
                           prize_value=bonus_value, weight=1, sort_order=1)
        await upsert_prize(session, reseller_id=None, label="پوچ", prize_type="none",
                           prize_value=0, weight=1, sort_order=2)

    async def _state(self, session, user: BotUser) -> LuckyWheelUserState:
        return (await session.execute(
            select(LuckyWheelUserState).where(LuckyWheelUserState.user_id == user.id)
            .execution_options(populate_existing=True)
        )).scalar_one()

    async def test_won_spin_is_usable_after_the_daily_cap_is_full(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9101)
            await self._wheel(session, daily=1)
            await self._prizes(session)

            first = await spin(session, user, idempotency_key="cap-1", random_fn=FIRST)
            self.assertEqual(first.prize_type, "free_spin")
            status = await get_user_wheel_status(session, user)
            self.assertTrue(status.can_spin, status.block_reason)
            self.assertEqual(status.bonus_spins_left, 1)

            second = await spin(session, user, idempotency_key="cap-2", random_fn=FIRST)
            self.assertTrue(second.used_free_spin)
            self.assertEqual(second.cost_points, 0)
            state = await self._state(session, user)
            self.assertEqual(state.spins_today, 1)
            self.assertEqual(state.bonus_spins_balance, 0)

            with self.assertRaisesRegex(ValueError, "سقف چرخش روزانه"):
                await spin(session, user, idempotency_key="cap-3", random_fn=FIRST)

    async def test_won_spin_skips_the_wait_and_does_not_restart_it(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9102)
            await self._wheel(session, daily=0, cooldown=3600)
            await self._prizes(session)

            await spin(session, user, idempotency_key="wait-1", random_fn=FIRST)
            started = (await self._state(session, user)).last_spin_at
            await spin(session, user, idempotency_key="wait-2", random_fn=FIRST)
            self.assertEqual((await self._state(session, user)).last_spin_at, started)
            with self.assertRaisesRegex(ValueError, "دقیقه|ساعت"):
                await spin(session, user, idempotency_key="wait-3", random_fn=FIRST)

    async def test_won_spin_cannot_land_on_another_won_spin(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9103)
            await self._wheel(session, daily=0)
            await self._prizes(session)

            await spin(session, user, idempotency_key="chain-1", random_fn=FIRST)
            again = await spin(session, user, idempotency_key="chain-2", random_fn=FIRST)
            self.assertEqual(again.prize_type, "none")

    async def test_won_spin_costs_no_points(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9104, points=10)
            await self._wheel(session, cost=10, daily=0)
            await self._prizes(session)

            await spin(session, user, idempotency_key="cost-1", random_fn=FIRST)
            await session.refresh(user)
            self.assertEqual(user.points_balance, 0)
            await spin(session, user, idempotency_key="cost-2", random_fn=FIRST)
            await session.refresh(user)
            self.assertEqual(user.points_balance, 0)

    async def test_won_spin_is_not_held_back_by_the_wallet_floor(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9105)
            await self._wheel(session, daily=0)
            await self._prizes(session)
            await spin(session, user, idempotency_key="floor-1", random_fn=FIRST)

            await set_setting(session, "lucky_wheel_min_wallet", "50000", reseller_id=None)
            self.assertTrue((await get_user_wheel_status(session, user)).can_spin)
            await spin(session, user, idempotency_key="floor-2", random_fn=FIRST)
            with self.assertRaisesRegex(ValueError, "موجودی کیف پول"):
                await spin(session, user, idempotency_key="floor-3", random_fn=FIRST)

    async def test_a_new_day_keeps_won_spins_next_to_the_daily_free_spins(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9106)
            await self._wheel(session, daily=0, free_daily=1)
            await self._prizes(session)
            session.add(LuckyWheelUserState(
                user_id=user.id, free_spins_balance=0, bonus_spins_balance=2, spins_today=3,
                spins_day=(_utc_now() - timedelta(days=1)).strftime("%Y-%m-%d"),
            ))
            await session.commit()

            status = await get_user_wheel_status(session, user)
            self.assertEqual(status.bonus_spins_left, 2)
            self.assertEqual(status.free_spins_left, 3)

    async def test_a_replayed_spin_grants_its_won_spins_once(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9107)
            await self._wheel(session, daily=0)
            await self._prizes(session, bonus_value=2)

            await spin(session, user, idempotency_key="replay", random_fn=FIRST)
            replay = await spin(session, user, idempotency_key="replay", random_fn=FIRST)
            self.assertTrue(replay.replayed)
            self.assertEqual((await self._state(session, user)).bonus_spins_balance, 2)

    async def test_only_won_spin_prizes_left_means_no_bonus_spin(self) -> None:
        async with self.Session() as session:
            user = await self._customer(session, 9108)
            await self._wheel(session, daily=0)
            await upsert_prize(session, reseller_id=None, label="دوباره", prize_type="free_spin",
                               prize_value=1, weight=1)
            await spin(session, user, idempotency_key="only-1", random_fn=FIRST)

            status = await get_user_wheel_status(session, user)
            self.assertFalse(status.can_spin)
            with self.assertRaisesRegex(ValueError, "استخر جوایز خالی"):
                await spin(session, user, idempotency_key="only-2", random_fn=FIRST)

    def test_won_spins_stop_at_the_cap(self) -> None:
        state = LuckyWheelUserState(bonus_spins_balance=MAX_BONUS_SPINS - 1)
        self.assertEqual(grant_bonus_spins(state, 5), 1)
        self.assertEqual(state.bonus_spins_balance, MAX_BONUS_SPINS)
        self.assertEqual(grant_bonus_spins(state, 1), 0)


class WheelBonusSpinMigrationTests(unittest.TestCase):
    def test_upgrade_twice_then_downgrade_keeps_rows(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "wheel_bonus_migration", ROOT / "alembic/versions/0179_wheel_bonus_spins.py"
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE lucky_wheel_user_state (id SERIAL PRIMARY KEY, user_id INTEGER, "
                "free_spins_balance INTEGER DEFAULT 0)"
            ))
            conn.execute(text("INSERT INTO lucky_wheel_user_state (user_id, free_spins_balance) VALUES (1, 2)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertEqual(conn.execute(text(
                    "SELECT bonus_spins_balance FROM lucky_wheel_user_state")).scalar(), 0)
                migration.downgrade()
                migration.downgrade()
            columns = {r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'lucky_wheel_user_state' AND table_schema = current_schema()")).all()}
            self.assertNotIn("bonus_spins_balance", columns)
            self.assertEqual(conn.execute(text("SELECT free_spins_balance FROM lucky_wheel_user_state")).scalar(), 2)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
