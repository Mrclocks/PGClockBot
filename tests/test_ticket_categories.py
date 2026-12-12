"""Ticket categories: per desk, bounded; a customer can only pick their desk's; staff filter by category."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import support
from app.db.models import BotUser, Ticket, TicketCategory
from app.services.customer_support import SupportActor, SupportError, open_customer_ticket
from app.services.ticket_categories import (
    MAX_CATEGORIES,
    CategoryError,
    add_category,
    delete_category,
    desk_category_id,
)
from app.services.ticket_rules import DEFAULT_RULES
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
SHOP = 7


class CategoryServiceTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.commit()

    async def test_desks_are_separate_bounded_and_validated(self) -> None:
        async with self.Session() as session:
            platform = await add_category(session, None, "  مالی  ")
            shop = await add_category(session, SHOP, "فنی")
            self.assertEqual(platform.title, "مالی")
            self.assertEqual(await desk_category_id(session, None, str(platform.id)), platform.id)
            for raw in (shop.id, "abc", True, "-1", 999999):
                with self.subTest(raw=raw), self.assertRaises(CategoryError):
                    await desk_category_id(session, None, raw)
            self.assertIsNone(await desk_category_id(session, None, ""))
            self.assertFalse(await delete_category(session, SHOP, platform.id))
            for bad in ("", "x" * 31):
                with self.assertRaises(CategoryError):
                    await add_category(session, None, bad)
            for i in range(MAX_CATEGORIES - 1):
                await add_category(session, None, f"c{i}")
            with self.assertRaises(CategoryError):
                await add_category(session, None, "one more")

    async def test_a_ticket_keeps_its_desks_category_and_refuses_another_desks(self) -> None:
        async with self.Session() as session:
            platform_id = int((await add_category(session, None, "مالی")).id)
            shop_id = int((await add_category(session, SHOP, "فنی")).id)
        actor = SupportActor(1, 1001, "a", None)
        async with self.Session() as session:
            with self.assertRaises(SupportError):
                await open_customer_ticket(session, actor, subject="s", body="b", rules=DEFAULT_RULES, category=shop_id)
        async with self.Session() as session:
            ticket_id = int((await open_customer_ticket(session, actor, subject="s", body="b", rules=DEFAULT_RULES,
                                                        category=platform_id)).id)
        async with self.Session() as session:
            self.assertEqual((await session.get(Ticket, ticket_id)).category_id, platform_id)
            await delete_category(session, None, platform_id)
        async with self.Session() as session:
            self.assertIsNone((await session.get(Ticket, ticket_id)).category_id, "a deleted category leaves none")

    async def test_bot_asks_for_a_category_first_and_ignores_another_desks(self) -> None:
        async with self.Session() as session:
            await add_category(session, None, "مالی")
            other = await add_category(session, SHOP, "فنی")
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        message = SimpleNamespace(answer=AsyncMock())
        token = set_shop_reseller_id(None)
        self.addCleanup(reset_shop_reseller_id, token)
        with patch.object(support, "get_all_settings", AsyncMock(return_value={})):
            async with self.Session() as session:
                await support.ask_category_or_subject(message, session, state, edit=False)
        markup = message.answer.await_args.kwargs["reply_markup"]
        self.assertTrue(any(b.callback_data.startswith("support:cat:") for row in markup.inline_keyboard for b in row))
        callback = SimpleNamespace(data=f"support:cat:{other.id}", answer=AsyncMock())
        async with self.Session() as session:
            await support.support_category(callback, session, state)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertIsNone((await state.get_data()).get("category_id"))


class CategoryWebTests(RoutesHarness):
    async def post(self, path: str, form: dict):
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, headers=headers, data={**form, "csrf_token": "token"})

    async def test_owner_adds_a_category_and_filters_the_list(self) -> None:
        response = await self.post("/tickets/categories/add", {"title": "مالی"})
        self.assertIn("stab=categories&saved=1", response.headers["location"])
        Session = async_sessionmaker(self.engine)
        async with Session() as session:
            category_id = int(await session.scalar(select(TicketCategory.id)))
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.flush()
            session.add_all([Ticket(id=5, user_id=1, subject="with-category", category_id=category_id),
                             Ticket(id=6, user_id=1, subject="without-category")])
            await session.commit()
        page = await self.call(OWNER_SESSION, "GET", f"/tickets?cat={category_id}")
        self.assertIn("with-category", page.text)
        self.assertNotIn("without-category", page.text)
        everything = await self.call(OWNER_SESSION, "GET", "/tickets")
        self.assertIn("without-category", everything.text)


class CategoryMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        spec = importlib.util.spec_from_file_location("cat_migration", ROOT / "alembic/versions/0151_ticket_categories.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE tickets (id INTEGER PRIMARY KEY, subject TEXT)"))
            conn.execute(sa.text("INSERT INTO tickets (id, subject) VALUES (1, 'old')"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            self.assertIsNone(conn.execute(sa.text("SELECT category_id FROM tickets")).scalar())
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("ticket_categories"))
            self.assertEqual(conn.execute(sa.text("SELECT subject FROM tickets")).scalar(), "old")
