"""A customer's support badge counts only answers they have not opened, and they can close their own ticket."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Ticket, TicketMessage
from app.services import customer_support
from app.services.customer_support import (
    SupportError,
    close_customer_ticket,
    count_unread_answers,
    customer_ticket_thread,
    list_customer_tickets,
    mark_answers_seen,
)
from app.services.ticket_rules import DEFAULT_RULES
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

SHOP, OTHER_SHOP = 5, 6
CUSTOMER, OTHER_CUSTOMER = 10, 11
STAFF_TG = 9000


class CustomerReadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP, telegram_id=5005, referral_code="o5", role="reseller"),
                BotUser(id=OTHER_SHOP, telegram_id=6006, referral_code="o6", role="reseller"),
                BotUser(id=CUSTOMER, telegram_id=1010, referral_code="c10", role="user"),
                BotUser(id=OTHER_CUSTOMER, telegram_id=1011, referral_code="c11", role="user"),
            ])
            await session.commit()
        retire = patch.object(customer_support, "retire_ticket_notices", new=AsyncMock(return_value=0))
        self.retire = retire.start()
        self.addCleanup(retire.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _ticket(self, *, user_id: int = CUSTOMER, shop_id: int | None = None, status: str = "answered") -> int:
        async with self.Session() as session:
            ticket = Ticket(user_id=user_id, reseller_id=shop_id, subject="vpn", status=status)
            session.add(ticket)
            await session.flush()
            session.add(TicketMessage(ticket_id=ticket.id, sender_id=1010, is_staff=False, body="down"))
            await session.commit()
            return int(ticket.id)

    async def _message(self, ticket_id: int, *, staff: bool = True, internal: bool = False) -> None:
        async with self.Session() as session:
            session.add(TicketMessage(ticket_id=ticket_id, sender_id=STAFF_TG if staff else 1010, is_staff=staff,
                                      is_internal=internal, body="answer"))
            await session.execute(sa.update(Ticket).where(Ticket.id == ticket_id).values(
                status="answered" if staff and not internal else "open"))
            await session.commit()

    async def _unread(self, shop_id: int | None = None, user_id: int = CUSTOMER) -> int:
        async with self.Session() as session:
            return await count_unread_answers(session, user_id, shop_id=shop_id)

    async def _open_thread(self, ticket_id: int, shop_id: int | None = None) -> dict:
        async with self.Session() as session:
            return await customer_ticket_thread(session, CUSTOMER, ticket_id, shop_id=shop_id, rules=DEFAULT_RULES)

    async def test_opening_the_thread_clears_the_badge_until_the_next_answer(self) -> None:
        ticket_id = await self._ticket()
        await self._message(ticket_id)
        self.assertEqual(await self._unread(), 1)
        thread = await self._open_thread(ticket_id)
        self.assertTrue(thread["has_new_answer"])
        self.assertEqual(await self._unread(), 0, "a read answer leaves the badge")
        self.assertFalse((await self._open_thread(ticket_id))["has_new_answer"], "reading it again changes nothing")
        await self._message(ticket_id)
        self.assertEqual(await self._unread(), 1, "a second answer on an «answered» ticket is unread again")

    async def test_an_internal_note_is_never_an_unread_answer(self) -> None:
        ticket_id = await self._ticket(status="open")
        await self._message(ticket_id)
        await self._open_thread(ticket_id)
        await self._message(ticket_id, internal=True)
        async with self.Session() as session:
            await session.execute(sa.update(Ticket).where(Ticket.id == ticket_id).values(status="answered"))
            await session.commit()
        self.assertEqual(await self._unread(), 0)

    async def test_marking_read_keeps_the_ticket_change_time(self) -> None:
        ticket_id = await self._ticket()
        await self._message(ticket_id)
        async with self.Session() as session:
            before = await session.scalar(sa.select(Ticket.updated_at).where(Ticket.id == ticket_id))
            await asyncio.sleep(0.01)
            self.assertTrue(await mark_answers_seen(session, ticket_id))
            after = await session.scalar(sa.select(Ticket.updated_at).where(Ticket.id == ticket_id))
        self.assertEqual(before, after, "the reopen window counts from the last real change")

    async def test_the_list_marks_only_tickets_with_an_unread_answer(self) -> None:
        unread = await self._ticket()
        await self._message(unread)
        read = await self._ticket()
        await self._message(read)
        await self._open_thread(read)
        waiting = await self._ticket(status="open")
        async with self.Session() as session:
            rows = {r["id"]: r["has_new_answer"] for r in await list_customer_tickets(session, CUSTOMER, shop_id=None)}
        self.assertEqual(rows, {unread: True, read: False, waiting: False})

    async def test_the_badge_counts_only_the_customers_tickets_at_this_desk(self) -> None:
        for user_id, shop_id in ((CUSTOMER, None), (CUSTOMER, SHOP), (OTHER_CUSTOMER, SHOP), (CUSTOMER, OTHER_SHOP)):
            await self._message(await self._ticket(user_id=user_id, shop_id=shop_id))
        self.assertEqual(await self._unread(None), 1)
        self.assertEqual(await self._unread(SHOP), 1)
        self.assertEqual(await self._unread(SHOP, OTHER_CUSTOMER), 1)

    async def test_another_customer_or_desk_cannot_read_the_thread(self) -> None:
        ticket_id = await self._ticket(shop_id=SHOP)
        await self._message(ticket_id)
        async with self.Session() as session:
            with self.assertRaises(SupportError):
                await customer_ticket_thread(session, OTHER_CUSTOMER, ticket_id, shop_id=SHOP, rules=DEFAULT_RULES)
            with self.assertRaises(SupportError):
                await customer_ticket_thread(session, CUSTOMER, ticket_id, shop_id=OTHER_SHOP, rules=DEFAULT_RULES)
        self.assertEqual(await self._unread(SHOP), 1, "a refused read marks nothing")

    async def test_the_customer_closes_their_ticket_once(self) -> None:
        ticket_id = await self._ticket(shop_id=SHOP)
        async with self.Session() as session:
            first, second = await asyncio.gather(
                close_customer_ticket(session, CUSTOMER, ticket_id, shop_id=SHOP),
                self._close_in_new_session(ticket_id, SHOP),
            )
        self.assertEqual(sorted([first, second]), [False, True], "two taps close it once")
        self.assertEqual(self.retire.await_count, 1, "staff notices are retired once")
        async with self.Session() as session:
            self.assertEqual(await session.scalar(sa.select(Ticket.status).where(Ticket.id == ticket_id)), "closed")
            self.assertFalse(await close_customer_ticket(session, CUSTOMER, ticket_id, shop_id=SHOP))

    async def _close_in_new_session(self, ticket_id: int, shop_id: int | None) -> bool:
        async with self.Session() as session:
            return await close_customer_ticket(session, CUSTOMER, ticket_id, shop_id=shop_id)

    async def test_another_customer_or_desk_cannot_close_the_ticket(self) -> None:
        ticket_id = await self._ticket(shop_id=SHOP)
        async with self.Session() as session:
            with self.assertRaises(SupportError):
                await close_customer_ticket(session, OTHER_CUSTOMER, ticket_id, shop_id=SHOP)
            with self.assertRaises(SupportError):
                await close_customer_ticket(session, CUSTOMER, ticket_id, shop_id=OTHER_SHOP)
            self.assertEqual(await session.scalar(sa.select(Ticket.status).where(Ticket.id == ticket_id)), "answered")
        self.retire.assert_not_awaited()


class TicketCustomerSeenMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0181_ticket_customer_seen.py"
        spec = importlib.util.spec_from_file_location("m0181", path)
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE tickets (id INTEGER PRIMARY KEY, subject TEXT)"))
            conn.execute(sa.text("INSERT INTO tickets (id, subject) VALUES (1, 'vpn')"))
            for down in (False, False, True):
                with Operations.context(MigrationContext.configure(conn)):
                    (migration.downgrade if down else migration.upgrade)()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("tickets")}
                self.assertEqual("customer_seen_message_id" in columns, not down)
                if not down:
                    self.assertIsNone(conn.execute(sa.text("SELECT customer_seen_message_id FROM tickets")).scalar())
            self.assertEqual(conn.execute(sa.text("SELECT subject FROM tickets")).scalar(), "vpn")


if __name__ == "__main__":
    unittest.main()
