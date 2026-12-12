"""Reopening a notification-bot notice in the main bot: its recipients only, until it expires."""
from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from alembic.migration import MigrationContext
from alembic.operations import Operations
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select, text

from app.bot.handlers.notify_bot_open import open_routed_notice
from app.db.models import NotifyBotHandoff
from app.services import notify_bot
from app.services import notify_bot_handoff as handoff
from tests.postgres_support import PostgresTestCase, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
TAPS = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="تأیید", callback_data="pay:ok:1")],
    [InlineKeyboardButton(text="وب", url="https://panel.example.com/p/1")],
])
LINKS_ONLY = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="وب", url="https://panel.example.com")]])


class HandoffTests(PostgresTestCase):
    async def save(self, *, recipients=(7001,), now=NOW) -> str:
        async with self.Session() as session:
            return await handoff.create_handoff(session, text="<b>notice</b>", markup=TAPS,
                                                recipients=list(recipients), now=now)

    async def open(self, token: str, telegram_id: int, now=NOW):
        async with self.Session() as session:
            return await handoff.open_handoff(session, token, telegram_id=telegram_id, now=now)

    async def test_a_recipient_gets_the_notice_back_with_its_buttons(self) -> None:
        token = await self.save()
        opened = await self.open(token, 7001)
        self.assertEqual(opened.text, "<b>notice</b>")
        self.assertEqual(opened.markup.inline_keyboard[0][0].callback_data, "pay:ok:1")

    async def test_someone_else_or_a_late_open_gets_nothing(self) -> None:
        token = await self.save()
        self.assertIsNone(await self.open(token, 9999))
        self.assertIsNone(await self.open(token, 7001, now=NOW + handoff.HANDOFF_TTL + timedelta(seconds=1)))
        self.assertIsNone(await self.open("nope" * 5, 7001))

    async def test_tokens_are_random_and_fit_a_start_link(self) -> None:
        first, second = await self.save(), await self.save()
        self.assertNotEqual(first, second)
        self.assertRegex(f"nb_{first}", handoff.START_PATTERN)

    async def test_expired_rows_are_purged_when_a_new_one_is_saved(self) -> None:
        await self.save(now=NOW - timedelta(days=30))
        await self.save()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(NotifyBotHandoff.id))), 1)

    async def test_a_notice_without_taps_keeps_only_its_links_and_saves_nothing(self) -> None:
        main_bot = MagicMock(me=AsyncMock(return_value=SimpleNamespace(username="pg_main_bot")))
        async with self.Session() as session:
            markup = await notify_bot.notify_bot_markup(session, main_bot, LINKS_ONLY, text="t", recipients=[7001])
            count = await session.scalar(select(func.count(NotifyBotHandoff.id)))
        self.assertEqual(markup.inline_keyboard[0][0].url, "https://panel.example.com")
        self.assertEqual(count, 0)
        main_bot.me.assert_not_awaited()

    async def test_without_a_main_bot_username_the_taps_are_dropped(self) -> None:
        main_bot = MagicMock(me=AsyncMock(return_value=SimpleNamespace(username=None)))
        async with self.Session() as session:
            markup = await notify_bot.notify_bot_markup(session, main_bot, TAPS, text="t", recipients=[7001])
        self.assertEqual([[b.url for b in row] for row in markup.inline_keyboard], [["https://panel.example.com/p/1"]])


class OpenHandlerTests(PostgresTestCase):
    async def tap(self, token: str, *, user_id: int, reseller: bool = False) -> AsyncMock:
        message = SimpleNamespace(from_user=SimpleNamespace(id=user_id), answer=AsyncMock())
        async with self.Session() as session:
            await open_routed_notice(message, SimpleNamespace(args=f"nb_{token}"), session, is_reseller_bot=reseller)
        return message.answer

    async def test_the_main_bot_sends_the_notice_with_its_buttons_to_a_recipient(self) -> None:
        async with self.Session() as session:
            token = await handoff.create_handoff(session, text="n", markup=TAPS, recipients=[7001])
        answer = await self.tap(token, user_id=7001)
        self.assertEqual(answer.await_args.args[0], "n")
        self.assertEqual(answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "pay:ok:1")

    async def test_another_person_or_a_shop_bot_is_refused(self) -> None:
        async with self.Session() as session:
            token = await handoff.create_handoff(session, text="n", markup=TAPS, recipients=[7001])
        self.assertEqual((await self.tap(token, user_id=8000)).await_args.args, (handoff.EXPIRED_TEXT,))
        self.assertEqual((await self.tap(token, user_id=7001, reseller=True)).await_args.args, (handoff.EXPIRED_TEXT,))


class HandoffMigrationTests(unittest.TestCase):
    def test_upgrade_twice_then_downgrade(self) -> None:
        spec = importlib.util.spec_from_file_location("handoff_migration", ROOT / "alembic/versions/0167_notify_bot_handoffs.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                conn.execute(text("INSERT INTO notify_bot_handoffs (token, text, markup, recipients, expires_at) "
                                  "VALUES ('t', 'x', '{}', '[1]', now())"))
                migration.downgrade()
                migration.downgrade()
                self.assertNotIn("notify_bot_handoffs", [r[0] for r in conn.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")).all()])
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
