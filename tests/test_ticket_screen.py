"""The staff ticket screen: one message per conversation, answers typed straight into it, and its access rules."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message
from sqlalchemy import select

from app.bot import ticket_access
from app.bot.handlers import ticket_screen
from app.db.models import BotChatMessage, BotUser, Ticket, TicketMessage, TicketStatus
from app.services import ticket_answers
from app.services.replaceable_notices import KIND_NOTICE
from app.services.ticket_conversation import (
    PAGE_CHARS,
    ScreenContext,
    neighbours,
    render_staff_screen,
    waiting_ticket_ids,
)
from app.services.ticket_notices import adopt_notice, ticket_notice_key, ticket_of_notice
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP = 7
OTHER_SHOP = 8
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
ADMIN = BotUser(id=99, telegram_id=9, referral_code="a", full_name="Admin")


def _message(mid: int, *, staff: bool = False, body: str = "x", minutes: int = 0, internal: bool = False,
             file: str | None = None) -> TicketMessage:
    return TicketMessage(id=mid, ticket_id=5, sender_id=9 if staff else 1001, is_staff=staff, is_internal=internal,
                         body=body, created_at=NOW + timedelta(minutes=minutes), attachment_file_id=file,
                         attachment_kind="photo" if file else None)


def _screen(messages: list[TicketMessage], *, status: str = "open", page: int = 0):
    ticket = Ticket(id=5, user_id=1, subject="<vpn>", status=status, updated_at=NOW - timedelta(hours=2))
    context = ScreenContext(BotUser(id=1, telegram_id=1001, full_name="Ali"), "اتصال", {9: "Sara"})
    return render_staff_screen(ticket, messages, context, now=NOW, page=page)


class RenderTests(unittest.TestCase):
    def test_messages_of_one_sender_share_a_heading_and_customer_text_is_escaped(self) -> None:
        screen = _screen([_message(1, body="<b>hi</b>"), _message(2, body="again", minutes=1),
                          _message(3, staff=True, body="ok", minutes=2)])
        self.assertEqual(screen.text.count("👤 <b>مشتری</b>"), 1)
        self.assertIn("&lt;b&gt;hi&lt;/b&gt;", screen.text)
        self.assertIn("&lt;vpn&gt;", screen.text)
        self.assertIn("🛡 <b>Sara</b>", screen.text)
        self.assertIn("🔴 منتظر پاسخ شما", screen.text)

    def test_a_note_is_marked_and_a_closed_ticket_offers_no_sending(self) -> None:
        screen = _screen([_message(1), _message(2, staff=True, internal=True, body="n", minutes=1)], status="closed")
        self.assertIn("مشتری نمی‌بیند", screen.text)
        self.assertNotIn("✍️", screen.text)

    def test_files_are_numbered_and_a_long_conversation_has_pages(self) -> None:
        long = [_message(i, body="y" * 1000, minutes=i * 20) for i in range(1, 8)]
        long.append(_message(8, file="F1", minutes=200))
        newest = _screen(long)
        self.assertGreater(newest.pages, 1)
        self.assertLess(len(newest.text), 4096)
        self.assertEqual([(f.number, f.message_id) for f in newest.files], [(1, 8)])
        oldest = _screen(long, page=newest.pages - 1)
        self.assertEqual(oldest.files, [])
        self.assertLessEqual(len(oldest.text), PAGE_CHARS + 1200)

    def test_neighbours_walk_the_waiting_queue(self) -> None:
        self.assertEqual(neighbours([3, 5, 9], 5), (3, 9))
        self.assertEqual(neighbours([3, 5, 9], 4), (None, 3))
        self.assertEqual(neighbours([], 4), (None, None))


class ScreenCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1", full_name="Ali"))
            await session.flush()
            session.add_all([
                Ticket(id=5, user_id=1, subject="vpn", status="open"),
                Ticket(id=6, user_id=1, subject="shop", status="open", reseller_id=SHOP),
                Ticket(id=7, user_id=1, subject="answered", status="answered"),
            ])
            await session.flush()
            session.add(TicketMessage(ticket_id=5, sender_id=1001, is_staff=False, body="help"))
            await session.commit()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=9, user_id=9))
        self.notify = AsyncMock()

    def patches(self, *, admin: bool = True):
        return (
            patch.object(ticket_access, "is_platform_admin", return_value=admin),
            patch.object(ticket_answers, "notify_ticket_message", self.notify),
            patch.object(ticket_screen, "safe_edit_text", AsyncMock(return_value=True)),
        )

    async def staff_messages(self) -> list[TicketMessage]:
        async with self.Session() as session:
            return list(await session.scalars(select(TicketMessage).where(TicketMessage.is_staff.is_(True))))

    def typed(self, text: str | None) -> MagicMock:
        message = MagicMock(spec=Message)
        message.text, message.message_id = text, 50
        message.chat = SimpleNamespace(id=9)
        message.bot = MagicMock(id=1, delete_message=AsyncMock())
        message.answer = AsyncMock(return_value=SimpleNamespace(message_id=60))
        message.reply_to_message = None
        return message

    async def open(self, ticket_id: int, user: BotUser = ADMIN, *, admin: bool = True, **kw) -> MagicMock:
        message = self.typed(None)
        message.message_id = 40
        callback = MagicMock(data=ticket_screen.screen_callback(ticket_id), answer=AsyncMock(), message=message,
                             bot=message.bot)
        p1, p2, p3 = self.patches(admin=admin)
        with p1, p2, p3:
            async with self.Session() as session:
                await ticket_screen.open_screen(callback, session, user, self.state, **kw)
        return callback

    async def send(self, text: str, *, admin: bool = True) -> MagicMock:
        message = self.typed(text)
        p1, p2, p3 = self.patches(admin=admin)
        with p1, p2, p3:
            async with self.Session() as session:
                await ticket_screen.screen_input(message, session, ADMIN, self.state)
        return message


class ScreenAccessTests(ScreenCase):
    async def test_staff_open_the_screen_and_their_next_message_goes_to_that_ticket(self) -> None:
        await self.open(5)
        self.assertEqual(await self.state.get_state(), ticket_screen.TicketScreenStates.focus.state)
        self.assertEqual((await self.state.get_data())["screen_id"], 40)

    async def test_platform_staff_cannot_open_a_shop_ticket(self) -> None:
        callback = await self.open(6)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertIsNone(await self.state.get_state())

    async def test_the_customer_cannot_open_the_staff_screen(self) -> None:
        async with self.Session() as session:
            customer = await session.get(BotUser, 1)
        callback = await self.open(5, customer, admin=False)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))

    async def test_another_shops_staff_cannot_open_the_ticket(self) -> None:
        staff = BotUser(id=50, telegram_id=50, referral_code="s50")
        actor = AsyncMock(return_value=(OTHER_SHOP, SimpleNamespace()))
        with patch.object(ticket_access, "load_reseller_actor", actor), \
                patch.object(ticket_access, "has_bot_perm", return_value=True):
            callback = await self.open(6, staff, admin=False, is_reseller_bot=True, reseller_owner_id=OTHER_SHOP)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))

    async def test_the_shops_own_staff_can_open_it(self) -> None:
        staff = BotUser(id=50, telegram_id=50, referral_code="s50")
        actor = AsyncMock(return_value=(SHOP, SimpleNamespace()))
        with patch.object(ticket_access, "load_reseller_actor", actor), \
                patch.object(ticket_access, "has_bot_perm", return_value=True):
            await self.open(6, staff, admin=False, is_reseller_bot=True, reseller_owner_id=SHOP)
        self.assertEqual((await self.state.get_data())["ticket_id"], 6)


class ScreenSendingTests(ScreenCase):
    async def test_a_typed_answer_reaches_the_customer_and_the_screen_moves_down(self) -> None:
        await self.open(5)
        message = await self.send("سلام <b>")
        [answer] = await self.staff_messages()
        self.assertEqual((answer.body, answer.is_internal), ("سلام <b>", False))
        self.notify.assert_awaited_once()
        self.assertTrue(self.notify.await_args.kwargs["from_staff"])
        deleted = [c.kwargs["message_id"] for c in message.bot.delete_message.await_args_list]
        self.assertEqual(sorted(deleted), [40, 50])
        self.assertEqual((await self.state.get_data())["screen_id"], 60)
        async with self.Session() as session:
            self.assertEqual((await session.get(Ticket, 5)).status, TicketStatus.ANSWERED.value)

    async def test_a_message_starting_with_the_mark_is_a_note_the_customer_never_gets(self) -> None:
        await self.open(5)
        await self.send("!  checked the panel")
        [note] = await self.staff_messages()
        self.assertEqual((note.body, note.is_internal), ("checked the panel", True))
        self.notify.assert_not_awaited()

    async def test_a_screen_left_open_too_long_sends_nothing(self) -> None:
        await self.open(5)
        await self.state.update_data(at=time.time() - ticket_screen.IDLE_SECONDS - 1)
        message = await self.send("late")
        self.assertEqual(await self.staff_messages(), [])
        self.assertIsNone(await self.state.get_state())
        message.bot.delete_message.assert_not_awaited()

    async def test_access_is_checked_again_for_every_message(self) -> None:
        await self.open(5)
        await self.send("hi", admin=False)
        self.assertEqual(await self.staff_messages(), [])
        self.assertIsNone(await self.state.get_state())

    async def test_close_with_a_message_sends_it_then_closes(self) -> None:
        await self.open(5)
        callback = MagicMock(data="tkv:cm:5", answer=AsyncMock(), message=self.typed(None), bot=MagicMock(id=1))
        p1, p2, p3 = self.patches()
        with p1, p2, p3, patch("app.services.tickets.retire_ticket_notices", AsyncMock(return_value=0)):
            async with self.Session() as session:
                await ticket_screen.close_with_message(callback, session, ADMIN, self.state)
            message = self.typed("bye")
            async with self.Session() as session:
                await ticket_screen.screen_input(message, session, ADMIN, self.state)
        [answer] = await self.staff_messages()
        self.assertEqual(answer.body, "bye")
        async with self.Session() as session:
            self.assertEqual((await session.get(Ticket, 5)).status, TicketStatus.CLOSED.value)
        self.assertIsNone(await self.state.get_state(), "a closed ticket's screen takes no more messages")

    async def test_a_closed_ticket_rejects_the_answer(self) -> None:
        await self.open(5)
        async with self.Session() as session:
            ticket = await session.get(Ticket, 5)
            ticket.status = TicketStatus.CLOSED.value
            await session.commit()
        message = await self.send("too late")
        self.assertEqual(await self.staff_messages(), [])
        message.answer.assert_awaited_once()


class NoticeReplyTests(ScreenCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(BotChatMessage(bot_id=1, chat_id=9, message_id=30, kind=KIND_NOTICE,
                                       sent_at=datetime.now(timezone.utc), replace_key=ticket_notice_key(5)))
            await session.commit()

    async def test_a_reply_to_a_notice_finds_its_ticket_only_in_that_chat(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await ticket_of_notice(session, bot_id=1, chat_id=9, message_id=30), 5)
            self.assertIsNone(await ticket_of_notice(session, bot_id=1, chat_id=10, message_id=30))
            self.assertIsNone(await ticket_of_notice(session, bot_id=2, chat_id=9, message_id=30))

    async def test_replying_to_a_notice_answers_that_ticket(self) -> None:
        message = self.typed("on it")
        message.reply_to_message = SimpleNamespace(message_id=30)
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            async with self.Session() as session:
                found = await ticket_screen.RepliesToTicketNotice()(message, session)
                await ticket_screen.reply_to_notice(message, session, ADMIN, self.state, **found)
        [answer] = await self.staff_messages()
        self.assertEqual((answer.ticket_id, answer.body), (5, "on it"))

    async def test_a_notice_turned_into_the_screen_is_no_longer_a_notice(self) -> None:
        async with self.Session() as session:
            await adopt_notice(session, bot_id=1, chat_id=9, message_id=30)
            self.assertIsNone(await ticket_of_notice(session, bot_id=1, chat_id=9, message_id=30))


class QueueTests(ScreenCase):
    async def test_the_queue_holds_only_this_desks_waiting_tickets(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await waiting_ticket_ids(session, None), [5])
            self.assertEqual(await waiting_ticket_ids(session, SHOP), [6])
            self.assertEqual(await waiting_ticket_ids(session, OTHER_SHOP), [])
