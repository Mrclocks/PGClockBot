"""Canned replies: per desk, bounded, filled per ticket, and only this ticket's staff can send one."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import sqlalchemy as sa
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import ticket_access
from app.bot.handlers import ticket_actions
from app.db.models import BotUser, ResellerProfile, Ticket, TicketCannedReply, TicketMessage
from app.services.ticket_canned import MAX_REPLIES, add_canned, delete_canned, fill_canned, list_canned
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
SHOP = 7


class CannedServiceTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1", full_name="Ali <b>Rezaei</b>"))
            await session.flush()
            session.add_all([Ticket(id=5, user_id=1, subject="vpn", status="open"),
                             Ticket(id=6, user_id=1, subject="shop", status="open", reseller_id=SHOP)])
            await session.commit()

    async def test_desks_are_separate_and_bounded(self) -> None:
        async with self.Session() as session:
            platform = await add_canned(session, None, title="سلام", body="سلام {name}")
            await add_canned(session, SHOP, title="فروشگاه", body="x")
            self.assertEqual([r.title for r in await list_canned(session, None)], ["سلام"])
            self.assertFalse(await delete_canned(session, SHOP, platform.id), "another desk cannot delete it")
            for bad in ({"title": "", "body": "x"}, {"title": "x" * 41, "body": "x"}, {"title": "t", "body": "y" * 1001}):
                with self.subTest(bad=str(bad)[:30]), self.assertRaises(ValueError):
                    await add_canned(session, None, **bad)
            for i in range(MAX_REPLIES - 1):
                await add_canned(session, None, title=f"t{i}", body="b")
            with self.assertRaises(ValueError):
                await add_canned(session, None, title="one more", body="b")

    async def test_only_name_and_ticket_are_filled(self) -> None:
        async with self.Session() as session:
            reply = await add_canned(session, None, title="t", body="{name} عزیز، تیکت {ticket} بررسی شد {other}")
            text = await fill_canned(session, reply, await session.get(Ticket, 5))
        self.assertEqual(text, "Ali عزیز، تیکت ۵ بررسی شد {other}")


class CannedBotTests(CannedServiceTests):
    async def tap(self, data: str, *, admin: bool, shop: int | None = None) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), bot=AsyncMock(), message=MagicMock())
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        handler = ticket_actions.tkt_canned_send if data.startswith("tkt:crs") else ticket_actions.tkt_canned_preview
        kwargs = {"state": state} if handler is ticket_actions.tkt_canned_send else {}
        with (patch.object(ticket_access, "is_platform_admin", return_value=admin),
              patch.object(ticket_actions, "safe_edit_text", AsyncMock()),
              patch("app.services.notifications.notify_ticket_message", AsyncMock())):
            async with self.Session() as session:
                user = await session.get(BotUser, 1) if not admin else BotUser(id=99, telegram_id=9, referral_code="a")
                await handler(callback, session, user, is_reseller_bot=shop is not None, reseller_owner_id=shop, **kwargs)
        return callback

    async def staff_messages(self) -> list[TicketMessage]:
        async with self.Session() as session:
            return list(await session.scalars(select(TicketMessage).where(TicketMessage.is_staff.is_(True))))

    async def test_staff_sends_the_filled_reply_once_per_tap(self) -> None:
        async with self.Session() as session:
            reply = await add_canned(session, None, title="t", body="سلام {name}")
        await self.tap(f"tkt:crs:5:{reply.id}", admin=True)
        [sent] = await self.staff_messages()
        self.assertEqual(sent.body, "سلام Ali")

    async def test_the_customer_or_another_desks_reply_cannot_be_sent(self) -> None:
        async with self.Session() as session:
            shop_reply = await add_canned(session, SHOP, title="t", body="x")
            platform_reply = await add_canned(session, None, title="t", body="y")
        customer = await self.tap(f"tkt:crs:5:{platform_reply.id}", admin=False)
        self.assertTrue(customer.answer.await_args.kwargs.get("show_alert"))
        wrong_desk = await self.tap(f"tkt:crs:5:{shop_reply.id}", admin=True)
        self.assertTrue(wrong_desk.answer.await_args.kwargs.get("show_alert"))
        self.assertEqual(await self.staff_messages(), [])


class CannedWebTests(RoutesHarness):
    async def post(self, session_payload: dict, path: str, form: dict):
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, headers=headers, data={**form, "csrf_token": "token"})

    async def rows(self) -> list[TicketCannedReply]:
        async with async_sessionmaker(self.engine)() as session:
            return list(await session.scalars(select(TicketCannedReply)))

    async def test_owner_adds_lists_and_deletes(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/canned/add", {"title": "لینک", "body": "لینک را دوباره وارد کنید"})
        self.assertIn("stab=canned&saved=1", response.headers["location"])
        [row] = await self.rows()
        self.assertIsNone(row.shop_id)
        page = await self.call(OWNER_SESSION, "GET", "/tickets?supports=1&stab=canned")
        self.assertIn("لینک را دوباره وارد کنید", page.text)
        await self.post(OWNER_SESSION, f"/tickets/canned/{row.id}/delete", {})
        self.assertEqual(await self.rows(), [])

    async def test_a_shop_without_settings_permission_is_refused(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                                  .values(web_permissions="dashboard,tickets"))
            await session.commit()
        shop = {**SHOP_SESSION, "permissions": ["dashboard", "tickets"]}
        response = await self.post(shop, "/tickets/canned/add", {"title": "x", "body": "y"})
        self.assertEqual(response.headers["location"], "/home")
        self.assertEqual(await self.rows(), [])


class CannedMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        spec = importlib.util.spec_from_file_location("canned_migration", ROOT / "alembic/versions/0150_ticket_canned_replies.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            self.assertTrue(sa.inspect(conn).has_table("ticket_canned_replies"))
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("ticket_canned_replies"))

    async def test_a_shop_with_settings_permission_manages_only_its_own_desk(self) -> None:
        shop = {**SHOP_SESSION, "permissions": ["dashboard", "tickets", "shop_settings"]}
        await self.post(shop, "/tickets/canned/add", {"title": "x", "body": "y"})
        [row] = await self.rows()
        self.assertEqual(row.shop_id, 5)
        async with async_sessionmaker(self.engine)() as session:
            session.add(TicketCannedReply(id=900, shop_id=None, title="p", body="q"))
            await session.commit()
        await self.post(shop, "/tickets/canned/900/delete", {})
        self.assertEqual(len(await self.rows()), 2, "a shop cannot delete the platform's reply")
