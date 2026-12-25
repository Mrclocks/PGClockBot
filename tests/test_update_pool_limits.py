"""Busy bots never block each other over database connections: one per update, some always free."""

from __future__ import annotations

import asyncio
import unittest
from collections import OrderedDict
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from aiogram.types import Update
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import chat_cleanup
from app.bot.chat_cleanup import ThrowawayLog
from app.bot.chat_screen import ChatScreenMiddleware
from app.db import Base
from app.db.models import BotChatMessage, Setting
from app.services import bot_updates
from app.services.bot_updates import MAX_CONCURRENT_PER_BOT, MAX_CONCURRENT_UPDATES, limits_for_pool
from app.services.chat_message_ledger import KIND_THROWAWAY, LedgerWriter
from tests.postgres_support import scoped_async_engine
from tests.test_chat_cleanup import _Chat

OLD_PANEL_ID = 3
CONNECTIONS = 2


def _start_update(chat_id: int) -> Update:
    now = int(datetime.now(timezone.utc).timestamp())
    return Update.model_validate({"update_id": chat_id, "message": {
        "message_id": 9, "date": now, "chat": {"id": chat_id, "type": "private"},
        "from": {"id": chat_id, "is_bot": False, "first_name": "u"}, "text": "/start"}})


class FirstUpdateAfterRestartTests(unittest.IsolatedAsyncioTestCase):
    """Every chat's first update after a restart reads its stored list; that may not need a second connection."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine(pool_size=CONNECTIONS, max_overflow=0, pool_timeout=0.5)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.writer = LedgerWriter(self.Session)
        for name, value in (("writer", self.writer), ("_log", ThrowawayLog()), ("_homes", ThrowawayLog()),
                            ("_kept", ThrowawayLog()), ("_loaded", OrderedDict())):
            patcher = patch.object(chat_cleanup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.writer.flush()
        await self.engine.dispose()

    async def _store_old_panel(self, *chat_ids: int) -> None:
        async with self.Session() as session:
            session.add_all([
                BotChatMessage(bot_id=1, chat_id=chat_id, message_id=OLD_PANEL_ID, kind=KIND_THROWAWAY,
                               sent_at=datetime.now(timezone.utc))
                for chat_id in chat_ids
            ])
            await session.commit()

    async def test_updates_that_hold_every_connection_still_tidy_their_chats(self) -> None:
        chats = [_Chat(chat_id=100 + i) for i in range(CONNECTIONS)]
        await self._store_old_panel(*(chat.chat.id for chat in chats))
        holding = 0
        all_holding = asyncio.Event()

        async def serve(chat: _Chat) -> None:
            async def handler(_event: Update, data: dict) -> None:
                nonlocal holding
                await data["session"].execute(text("SELECT 1"))
                holding += 1
                if holding == CONNECTIONS:
                    all_holding.set()
                await all_holding.wait()
                await chat_cleanup.sweep_above(chat.message())

            async with self.Session() as session:
                await ChatScreenMiddleware()(handler, _start_update(chat.chat.id), {"session": session, "bot": chat.bot})

        await asyncio.wait_for(asyncio.gather(*(serve(chat) for chat in chats)), 10)

        for chat in chats:
            self.assertIn(OLD_PANEL_ID, chat.deleted())

    async def _load(self, session: AsyncSession, chat_id: int = 100) -> None:
        await chat_cleanup.load_before_update(session, (1, chat_id))

    async def test_reading_the_list_gives_the_connection_back(self) -> None:
        async with self.Session() as session:
            await self._load(session)
            self.assertFalse(session.in_transaction())

    async def test_a_failed_read_keeps_what_the_update_already_wrote(self) -> None:
        broken = OperationalError("select", {}, Exception("x"))
        async with self.Session() as session:
            session.add(Setting(key="written_before", value="1"))
            await session.flush()
            with patch.object(chat_cleanup, "load_chat", side_effect=broken):
                await self._load(session)
            await session.commit()
            self.assertEqual(await session.scalar(select(Setting.value).where(Setting.key == "written_before")), "1")

    async def test_a_database_that_does_not_answer_only_skips_the_old_messages(self) -> None:
        async with self.Session() as session:
            for chat_id, error in enumerate((TimeoutError(), asyncio.TimeoutError(), OSError("gone")), start=200):
                with patch.object(chat_cleanup, "load_chat", side_effect=error):
                    await self._load(session, chat_id)
            self.assertEqual(await session.scalar(text("SELECT 1")), 1)

    async def test_a_failed_read_leaves_the_session_usable(self) -> None:
        async def fail(session: AsyncSession, _key: tuple[int, int]) -> None:
            await session.execute(text("SELECT * FROM no_such_table"))

        async with self.Session() as session:
            with patch.object(chat_cleanup, "load_chat", fail):
                await self._load(session)
            self.assertEqual(await session.scalar(text("SELECT 1")), 1)


class LimitsForPoolTests(unittest.TestCase):
    def test_some_connections_always_stay_free(self) -> None:
        for connections in range(2, 201):
            with self.subTest(connections=connections):
                running = limits_for_pool(connections).concurrent
                self.assertGreaterEqual(running, 1)
                self.assertLess(running, connections)
                self.assertLessEqual(running, MAX_CONCURRENT_UPDATES)

    def test_the_default_pool_lets_several_busy_bots_run_side_by_side(self) -> None:
        limits = limits_for_pool(30)
        self.assertEqual(limits.concurrent_per_bot, MAX_CONCURRENT_PER_BOT)
        self.assertGreaterEqual(limits.concurrent, 3 * MAX_CONCURRENT_PER_BOT)

    def test_a_single_connection_still_serves_one_update(self) -> None:
        self.assertEqual(limits_for_pool(1).concurrent, 1)

    def test_the_process_scheduler_follows_the_configured_pool(self) -> None:
        settings = SimpleNamespace(db_pool_size=4, db_max_overflow=1)
        with (patch.object(bot_updates, "_scheduler", None),
              patch.object(bot_updates, "get_settings", return_value=settings)):
            self.assertEqual(bot_updates.get_update_scheduler()._limits.concurrent, 4)
