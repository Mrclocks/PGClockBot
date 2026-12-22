"""A person's step in a bot conversation survives a restart, and a database problem never blocks the bot."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import sqlalchemy as sa
from aiogram.fsm.storage.base import StorageKey
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, update

from app.bot.state_storage import PostgresStateStorage, row_key
from app.db.models import BotState
from app.services.bot_states import STATE_MAX_AGE, purge_old_steps
from tests.postgres_support import PostgresTestCase, scoped_sync_engine

KEY = StorageKey(bot_id=1, chat_id=5, user_id=5)
OTHER_BOT = StorageKey(bot_id=2, chat_id=5, user_id=5)


class StateStorageTests(PostgresTestCase):
    def storage(self, **options) -> PostgresStateStorage:
        return PostgresStateStorage(self.Session, **options)

    async def rows(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(BotState)) or 0)

    async def test_a_step_is_read_back_after_a_restart_with_its_types(self) -> None:
        data = {
            "amount": 1000, "gb": 1.5, "ids": {3, 4}, "pair": (1, "a"), "by_id": {7: {"on": True}},
            "price": Decimal("10.50"), "day": date(2026, 1, 2), "at": datetime(2026, 1, 2, tzinfo=timezone.utc),
            "raw": b"\x00x", "text": "سلام", "none": None, "tagged": {"__type__": "set", "v": [1]},
        }
        before = self.storage()
        await before.set_state(KEY, "Buy:amount")
        await before.set_data(KEY, data)
        await before.close()
        after = self.storage()
        self.assertEqual(await after.get_state(KEY), "Buy:amount")
        self.assertEqual(await after.get_data(KEY), data)

    async def test_the_same_person_in_another_bot_has_another_step(self) -> None:
        storage = self.storage()
        await storage.set_state(KEY, "Buy:amount")
        await storage.close()
        self.assertIsNone(await self.storage().get_state(OTHER_BOT))

    async def test_a_finished_step_leaves_no_row(self) -> None:
        storage = self.storage()
        await storage.set_state(KEY, "Buy:amount")
        await storage.close()
        self.assertEqual(await self.rows(), 1)
        restarted = self.storage()
        await restarted.set_state(KEY, None)
        await restarted.set_data(KEY, {})
        await restarted.close()
        self.assertEqual(await self.rows(), 0)

    async def test_an_idle_person_writes_nothing(self) -> None:
        storage = self.storage()
        await storage.set_state(KEY, None)
        await storage.set_data(KEY, {})
        await storage.close()
        self.assertEqual(await self.rows(), 0)

    async def test_a_typed_secret_is_not_stored_in_clear(self) -> None:
        storage = self.storage()
        await storage.set_data(KEY, {"token": "123456:very-secret"})
        await storage.close()
        async with self.Session() as session:
            self.assertNotIn("very-secret", await session.scalar(select(BotState.payload)))

    async def test_a_step_with_a_live_object_works_until_the_restart_and_is_not_half_stored(self) -> None:
        storage = self.storage()
        live = object()
        await storage.set_state(KEY, "Form:step")
        await storage.set_data(KEY, {"live": live})
        await storage.close()
        self.assertIs((await storage.get_data(KEY))["live"], live)
        self.assertIsNone(await self.storage().get_state(KEY))

    async def test_a_database_outage_keeps_the_bot_answering_and_the_step_is_stored_later(self) -> None:
        storage = self.storage()
        real, storage._sessions = storage._sessions, _broken
        with self.assertLogs("app.bot.state_storage", "WARNING"):
            await storage.set_state(KEY, "Buy:amount")
            await asyncio.sleep(0.05)
        self.assertEqual(await storage.get_state(KEY), "Buy:amount")
        storage._sessions = real
        await storage.close()
        self.assertEqual(await self.storage().get_state(KEY), "Buy:amount")

    async def test_updates_arriving_together_share_one_step(self) -> None:
        first = self.storage()
        await first.set_state(KEY, "Buy:amount")
        await first.close()
        storage = self.storage()
        await asyncio.gather(storage.get_state(KEY), storage.set_data(KEY, {"a": 1}), storage.get_data(KEY))
        self.assertEqual((await storage.get_state(KEY), await storage.get_data(KEY)), ("Buy:amount", {"a": 1}))
        await storage.close()

    async def test_memory_is_bounded_and_forgotten_people_are_read_again(self) -> None:
        storage = self.storage(cached=2)
        for user in range(5):
            await storage.set_state(StorageKey(bot_id=1, chat_id=user, user_id=user), f"S:{user}")
        await storage.close()
        await storage.get_state(StorageKey(bot_id=1, chat_id=9, user_id=9))
        self.assertLessEqual(len(storage._steps), 2)
        self.assertEqual(await storage.get_state(StorageKey(bot_id=1, chat_id=0, user_id=0)), "S:0")

    async def test_a_week_old_step_is_forgotten(self) -> None:
        storage = self.storage()
        await storage.set_state(KEY, "Buy:amount")
        await storage.close()
        async with self.Session() as session:
            old = datetime.now(timezone.utc) - STATE_MAX_AGE - timedelta(minutes=1)
            await session.execute(update(BotState).where(BotState.key == row_key(KEY)).values(updated_at=old))
            await session.commit()
            self.assertIsNone(await self.storage().get_state(KEY))
            self.assertEqual(await purge_old_steps(session), 1)


def _broken():
    raise ConnectionRefusedError("database is down")


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0187_bot_states_job_runs.py"
        spec = importlib.util.spec_from_file_location("bot_states_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
            for table in ("bot_states", "job_last_runs"):
                self.assertTrue(sa.inspect(conn).has_table(table))
            migration.downgrade()
            for table in ("bot_states", "job_last_runs"):
                self.assertFalse(sa.inspect(conn).has_table(table))
            migration.upgrade()


if __name__ == "__main__":
    unittest.main()
