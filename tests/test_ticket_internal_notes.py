"""Ticket internal notes: staff only, never shown or sent to the customer, never change the ticket."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers.ticket_actions import _thread_preview
from app.db.models import BotUser, Ticket, TicketMessage
from app.services.customer_support import customer_ticket_thread
from app.services.ticket_reminders import due_tickets
from app.services.ticket_rules import DEFAULT_RULES
from app.services.tickets import add_internal_note, customer_visible, get_ticket
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
OLD = datetime.now(timezone.utc) - timedelta(days=2)


class InternalNoteServiceTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.flush()
            session.add(Ticket(id=5, user_id=1, subject="vpn", status="answered"))
            await session.flush()
            session.add_all([TicketMessage(ticket_id=5, sender_id=1001, body="سلام", created_at=OLD),
                             TicketMessage(ticket_id=5, sender_id=9, is_staff=True, body="بررسی می‌کنیم", created_at=OLD)])
            await session.commit()
            await session.execute(update(Ticket).where(Ticket.id == 5).values(updated_at=OLD))
            await session.commit()

    async def note(self, body: str = "کاربر مشکوک به اشتراک‌گذاری است") -> None:
        async with self.Session() as session:
            await add_internal_note(session, await session.get(Ticket, 5), body, 9)

    async def test_a_note_keeps_the_status_and_the_closing_clock(self) -> None:
        await self.note()
        async with self.Session() as session:
            ticket = await session.get(Ticket, 5)
            self.assertEqual(ticket.status, "answered")
            self.assertLess(ticket.updated_at, datetime.now(timezone.utc) - timedelta(days=1))

    async def test_empty_or_long_notes_are_refused(self) -> None:
        for body in ("  ", "x" * 2001):
            with self.subTest(length=len(body)), self.assertRaises(ValueError):
                await self.note(body)

    async def test_the_customer_never_sees_a_note(self) -> None:
        await self.note("<b>secret</b>")
        async with self.Session() as session:
            thread = await customer_ticket_thread(session, 1, 5, shop_id=None, rules=DEFAULT_RULES)
            ticket = await get_ticket(session, 5)
        self.assertNotIn("secret", str(thread))
        self.assertEqual(len(customer_visible(ticket.messages)), 2)
        customer_view = _thread_preview(ticket, as_staff=False)
        staff_view = _thread_preview(ticket, as_staff=True, opener=SimpleNamespace(full_name="a", username=None, telegram_id=1))
        self.assertNotIn("secret", customer_view)
        self.assertIn("یادداشت داخلی", staff_view)
        self.assertIn("&lt;b&gt;secret", staff_view)

    async def test_a_note_does_not_restart_the_wait_for_an_answer(self) -> None:
        async with self.Session() as session:
            await session.execute(update(Ticket).where(Ticket.id == 5).values(status="open"))
            await session.commit()
        await self.note()
        now = datetime.now(timezone.utc)
        async with self.Session() as session:
            due = await due_tickets(session, {0: now - timedelta(hours=1)})
        self.assertEqual([d.ticket_id for d in due], [5], "the note is not an answer")


class InternalNoteWebTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.flush()
            session.add(Ticket(id=5, user_id=1, subject="vpn", status="open"))
            await session.commit()

    async def post(self, session_payload: dict, path: str, form: dict):
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, headers=headers, data={**form, "csrf_token": "token"})

    async def notes(self) -> list[TicketMessage]:
        async with self.Session() as session:
            return list(await session.scalars(select(TicketMessage).where(TicketMessage.is_internal.is_(True))))

    async def test_owner_adds_a_note_and_sees_it_marked(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/note", {"body": "یادداشت"})
        self.assertIn("ok=tg_noted", response.headers["location"])
        [note] = await self.notes()
        self.assertTrue(note.is_staff)
        page = await self.call(OWNER_SESSION, "GET", "/tickets?tg=5")
        self.assertIn("ticket-msg--note", page.text)
        self.assertIn("مشتری نمی‌بیند", page.text)

    async def test_a_shop_cannot_note_a_platform_ticket(self) -> None:
        shop = {**SHOP_SESSION, "permissions": ["dashboard", "tickets"]}
        response = await self.post(shop, "/tickets/bot/5/note", {"body": "x"})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.notes(), [])


class InternalNoteMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_drops_notes_not_messages(self) -> None:
        spec = importlib.util.spec_from_file_location("notes_migration", ROOT / "alembic/versions/0149_ticket_internal_notes.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE ticket_messages (id INTEGER PRIMARY KEY, body TEXT)"))
            conn.execute(sa.text("INSERT INTO ticket_messages (id, body) VALUES (1, 'old')"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            self.assertEqual(conn.execute(sa.text("SELECT is_internal FROM ticket_messages")).scalar(), False)
            conn.execute(sa.text("INSERT INTO ticket_messages (id, body, is_internal) VALUES (2, 'note', true)"))
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertEqual(conn.execute(sa.text("SELECT array_agg(body) FROM ticket_messages")).scalar(), ["old"])
