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
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message
from sqlalchemy import select

from app.bot import ticket_access
from app.bot.handlers import ticket_close, ticket_screen
from app.db.models import BotChatMessage, BotUser, Ticket, TicketMessage, TicketStatus
from app.services import ticket_answers, ticket_live_screens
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
        message.caption = message.photo = message.document = message.entities = message.caption_entities = None
        message.chat = SimpleNamespace(id=9)
        message.bot = MagicMock(id=1, delete_message=AsyncMock())
        message.answer = AsyncMock(return_value=SimpleNamespace(message_id=60))
        message.html_text = text
        message.reply_to_message = None
        message.from_user = SimpleNamespace(id=9)
        return message

    async def open(self, ticket_id: int, user: BotUser = ADMIN, *, admin: bool = True, **kw) -> MagicMock:
        message = self.typed(None)
        message.message_id = 40
        callback = MagicMock(data=ticket_screen.screen_callback(ticket_id), answer=AsyncMock(), message=message,
                             bot=message.bot, from_user=SimpleNamespace(id=9))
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

    async def test_back_from_an_opened_file_draws_the_screen_and_removes_the_file(self) -> None:
        opened = self.typed(None)
        opened.message_id, opened.photo = 70, [SimpleNamespace(file_id="PHOTO-ID")]
        opened.answer = AsyncMock(return_value=SimpleNamespace(message_id=71))
        opened.delete = AsyncMock()
        callback = MagicMock(data=ticket_screen.screen_callback(5), answer=AsyncMock(), message=opened,
                             bot=opened.bot, from_user=SimpleNamespace(id=9))
        edit = AsyncMock(return_value=True)
        with patch.object(ticket_access, "is_platform_admin", return_value=True), \
                patch.object(ticket_screen, "safe_edit_text", edit):
            async with self.Session() as session:
                await ticket_screen.open_screen(callback, session, ADMIN, self.state)
        edit.assert_not_awaited()
        opened.delete.assert_awaited_once()
        self.assertEqual((await self.state.get_data())["screen_id"], 71)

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

    async def test_the_redrawn_screen_shows_the_answer_just_sent(self) -> None:
        await self.open(5)
        message = await self.send("answer-text-42")
        self.assertIn("answer-text-42", message.answer.await_args.args[0])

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
        with p1, p2, p3, patch.object(ticket_close, "safe_edit_text", AsyncMock()), \
                patch("app.services.tickets.retire_ticket_notices", AsyncMock(return_value=0)):
            async with self.Session() as session:
                await ticket_close.close_with_text(callback, session, ADMIN, self.state)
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


class AnswerContentTests(ScreenCase):
    def photo(self, caption: str | None = None) -> MagicMock:
        message = self.typed(None)
        message.caption = caption
        message.photo = [SimpleNamespace(file_id="small", file_size=1), SimpleNamespace(file_id="PHOTO-ID", file_size=9)]
        return message

    async def deliver(self, message: MagicMock) -> None:
        await self.open(5)
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            async with self.Session() as session:
                await ticket_screen.screen_input(message, session, ADMIN, self.state)

    async def test_a_photo_is_saved_with_the_answer_and_its_delivery_is_recorded(self) -> None:
        self.notify.return_value = SimpleNamespace(message_id=777)
        await self.deliver(self.photo("screenshot"))
        [answer] = await self.staff_messages()
        self.assertEqual((answer.body, answer.attachment_file_id, answer.attachment_kind), ("screenshot", "PHOTO-ID", "photo"))
        self.assertEqual(answer.customer_message_id, 777)
        self.assertEqual(self.notify.await_args.kwargs["answer"].attachment.file_id, "PHOTO-ID")

    async def test_a_photo_without_caption_gets_a_label(self) -> None:
        self.notify.return_value = None
        await self.deliver(self.photo())
        [answer] = await self.staff_messages()
        self.assertEqual(answer.body, "📎 پیوست")
        self.assertIsNone(answer.customer_message_id, "nothing reached the customer, so there is nothing to take back")

    async def test_formatting_is_kept_for_the_customer_and_the_screen(self) -> None:
        message = self.typed("bold")
        message.entities = [SimpleNamespace(type="bold")]
        message.html_text = "<b>bold</b>"
        await self.deliver(message)
        [answer] = await self.staff_messages()
        self.assertEqual((answer.body, answer.body_html), ("bold", "<b>bold</b>"))
        self.assertIn("<b>bold</b>", _screen([answer]).text)

    async def test_an_unsafe_file_is_refused(self) -> None:
        message = self.typed(None)
        message.document = SimpleNamespace(file_id="DOC", mime_type="text/html", file_name="x.html", file_size=5)
        await self.deliver(message)
        self.assertEqual(await self.staff_messages(), [])
        message.answer.assert_awaited_once()

    def test_a_customer_message_never_renders_stored_markup(self) -> None:
        hostile = _message(1, body="<b>x</b>")
        hostile.body_html = "<b>x</b>"
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", _screen([hostile]).text)


class CustomerAnswerMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_file_goes_with_the_ticket_and_escaped_subject_as_its_caption(self) -> None:
        from app.services.ticket_answer_message import StaffAnswer, send_staff_answer
        from app.services.tickets import TicketAttachment

        bot = MagicMock(send_photo=AsyncMock(), send_document=AsyncMock(), send_message=AsyncMock())
        answer = StaffAnswer("answer-body", None, TicketAttachment("DOC", "document", "a.pdf", 5))
        await send_staff_answer(bot, 1001, ticket_id=5, subject="<s>" * 400, answer=answer, markup=None)
        caption = bot.send_document.await_args.kwargs["caption"]
        self.assertLessEqual(len(caption), 1024)
        self.assertIn("#5", caption)
        self.assertIn("&lt;s&gt;", caption)
        self.assertNotIn("answer-body", caption, "the answer is read in the conversation screen")
        bot.send_photo.assert_not_awaited()

    def test_only_a_file_needs_its_own_message(self) -> None:
        from app.services.ticket_answer_message import StaffAnswer
        from app.services.tickets import TicketAttachment

        self.assertFalse(StaffAnswer("b", "<i>b</i>").needs_message, "formatting stays for the screen")
        self.assertTrue(StaffAnswer("b", None, TicketAttachment("F", "photo", None, 1)).needs_message)

class AnswerDeliveryMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_the_messages(self) -> None:
        import importlib.util
        from pathlib import Path

        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        from tests.postgres_support import scoped_sync_engine

        path = Path(__file__).resolve().parents[1] / "alembic/versions/0164_ticket_answer_delivery.py"
        spec = importlib.util.spec_from_file_location("answer_delivery_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE ticket_messages (id INTEGER PRIMARY KEY, body TEXT)"))
            conn.execute(sa.text("INSERT INTO ticket_messages VALUES (1, 'kept')"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("ticket_messages")}
            self.assertTrue({"body_html", "customer_message_id"} <= columns)
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("ticket_messages")}
            self.assertFalse({"body_html", "customer_message_id"} & columns)
            self.assertEqual(conn.execute(sa.text("SELECT body FROM ticket_messages")).scalar(), "kept")


class TakeBackTests(ScreenCase):
    async def answered(self, *, sender: int = 9, minutes_ago: int = 1, delivered: bool = True) -> int:
        async with self.Session() as session:
            row = TicketMessage(ticket_id=5, sender_id=sender, is_staff=True, body="oops",
                                customer_message_id=700 if delivered else None,
                                created_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago))
            session.add(row)
            ticket = await session.get(Ticket, 5)
            ticket.status = TicketStatus.ANSWERED.value
            await session.commit()
            return int(row.id)

    async def tap(self, message_id: int) -> MagicMock:
        bot = MagicMock(id=1, delete_message=AsyncMock())
        callback = MagicMock(data=f"tkv:u:{message_id}", answer=AsyncMock(), message=self.typed(None), bot=bot,
                             from_user=SimpleNamespace(id=9))
        p1, p2, p3 = self.patches()
        with p1, p2, p3 as edit:
            async with self.Session() as session:
                await ticket_screen.take_back(callback, session, ADMIN, self.state)
        callback.screen = edit.await_args.args[1] if edit.await_args else None
        return callback

    async def test_a_fresh_answer_leaves_the_ticket_and_the_customers_chat_once(self) -> None:
        message_id = await self.answered()
        first = await self.tap(message_id)
        first.bot.delete_message.assert_awaited_once_with(chat_id=1001, message_id=700)
        self.assertNotIn("oops", first.screen, "the redrawn screen no longer shows the answer")
        self.assertEqual(await self.staff_messages(), [])
        async with self.Session() as session:
            self.assertEqual((await session.get(Ticket, 5)).status, TicketStatus.OPEN.value)
        second = await self.tap(message_id)
        self.assertTrue(second.answer.await_args.kwargs.get("show_alert"))
        second.bot.delete_message.assert_not_awaited()

    async def test_an_old_answer_or_another_staff_members_answer_stays(self) -> None:
        for kwargs in ({"minutes_ago": 6}, {"sender": 77}, {"delivered": False}):
            with self.subTest(**kwargs):
                message_id = await self.answered(**kwargs)
                callback = await self.tap(message_id)
                self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
                callback.bot.delete_message.assert_not_awaited()
                async with self.Session() as session:
                    self.assertIsNotNone(await session.get(TicketMessage, message_id))
                    await session.delete(await session.get(TicketMessage, message_id))
                    await session.commit()

    async def test_an_answer_the_customer_already_replied_to_stays(self) -> None:
        message_id = await self.answered()
        async with self.Session() as session:
            session.add(TicketMessage(ticket_id=5, sender_id=1001, is_staff=False, body="thanks"))
            await session.commit()
        callback = await self.tap(message_id)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))

    async def test_staff_without_access_cannot_take_back(self) -> None:
        message_id = await self.answered()
        callback = MagicMock(data=f"tkv:u:{message_id}", answer=AsyncMock(), bot=MagicMock(id=1, delete_message=AsyncMock()))
        p1, p2, p3 = self.patches(admin=False)
        with p1, p2, p3:
            async with self.Session() as session:
                await ticket_screen.take_back(callback, session, BotUser(id=50, telegram_id=9, referral_code="x"),
                                              self.state)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertEqual(len(await self.staff_messages()), 1)

    def test_only_the_latest_delivered_own_answer_is_offered(self) -> None:
        from app.services.ticket_answers import undoable_answer

        now = datetime.now(timezone.utc)
        own = TicketMessage(id=2, sender_id=9, is_staff=True, is_internal=False, customer_message_id=1, created_at=now)
        note = TicketMessage(id=3, sender_id=9, is_staff=True, is_internal=True, created_at=now)
        self.assertIs(undoable_answer([own, note], 9, now), own)
        self.assertIsNone(undoable_answer([own], 8, now))
        self.assertIsNone(undoable_answer([own], 9, now + timedelta(minutes=6)))


class CloseReasonTests(ScreenCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(BotUser(id=2, telegram_id=1002, referral_code="c2"))
            await session.flush()
            session.add_all([Ticket(id=8, user_id=1, subject="earlier", status="open"),
                             Ticket(id=9, user_id=2, subject="someone else", status="open"),
                             Ticket(id=10, user_id=1, subject="shop", status="open", reseller_id=SHOP)])
            await session.commit()

    async def close_by(self, code: str, text: str) -> MagicMock:
        await self.open(5)
        callback = MagicMock(data=f"tkv:{code}:5", answer=AsyncMock(), message=self.typed(None), bot=MagicMock(id=1))
        message = self.typed(text)
        p1, p2, p3 = self.patches()
        with p1, p2, p3, patch.object(ticket_close, "safe_edit_text", AsyncMock()), \
                patch("app.services.tickets.retire_ticket_notices", AsyncMock(return_value=0)):
            async with self.Session() as session:
                await ticket_close.close_with_text(callback, session, ADMIN, self.state)
                await ticket_screen.screen_input(message, session, ADMIN, self.state)
        return message

    async def status(self) -> str:
        async with self.Session() as session:
            return (await session.get(Ticket, 5)).status

    async def test_a_duplicate_names_the_customers_other_ticket_then_closes(self) -> None:
        await self.close_by("dp", "#۸")
        [answer] = await self.staff_messages()
        self.assertIn("#۸", answer.body)
        self.assertEqual(await self.status(), TicketStatus.CLOSED.value)

    async def test_another_customers_or_another_desks_ticket_is_not_a_duplicate(self) -> None:
        for number in ("9", "10", "5", "abc", "1" * 13):
            with self.subTest(number=number):
                message = await self.close_by("dp", number)
                self.assertEqual(await self.staff_messages(), [])
                self.assertEqual(await self.status(), TicketStatus.OPEN.value)
                message.answer.assert_awaited_once()

    async def test_a_refusal_sends_the_reason_or_the_default_one(self) -> None:
        await self.close_by("rj", ".")
        [answer] = await self.staff_messages()
        self.assertIn("قابل پیگیری نیست", answer.body)
        self.assertEqual(await self.status(), TicketStatus.CLOSED.value)

    async def test_a_photo_is_not_a_reason(self) -> None:
        await self.open(5)
        await self.state.update_data(mode=ticket_screen.MODE_REJECT)
        photo = self.typed(None)
        photo.photo = [SimpleNamespace(file_id="P", file_size=1)]
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            async with self.Session() as session:
                await ticket_screen.screen_input(photo, session, ADMIN, self.state)
        self.assertEqual(await self.staff_messages(), [])
        self.assertEqual(await self.status(), TicketStatus.OPEN.value)


class LiveScreenTests(ScreenCase):
    def tearDown(self) -> None:
        ticket_live_screens._screens.clear()
        super().tearDown()

    async def customer_writes(self, ticket_id: int, body: str) -> None:
        async with self.Session() as session:
            session.add(TicketMessage(ticket_id=ticket_id, sender_id=1001, is_staff=False, body=body))
            await session.commit()

    async def refresh(self, ticket_id: int, chats: list[int], bot: MagicMock | None = None) -> set[int]:
        bot = bot or MagicMock(id=1, edit_message_text=AsyncMock())
        async with self.Session() as session:
            return await ticket_live_screens.refresh_screens(bot, session, ticket_id, chats)

    async def test_a_customer_message_redraws_the_open_screen_in_place(self) -> None:
        await self.open(5)
        await self.customer_writes(5, "new-customer-line")
        bot = MagicMock(id=1, edit_message_text=AsyncMock())
        self.assertEqual(await self.refresh(5, [9, 10], bot), {9})
        kwargs = bot.edit_message_text.await_args.kwargs
        self.assertEqual((kwargs["chat_id"], kwargs["message_id"]), (9, 40))
        self.assertIn("new-customer-line", kwargs["text"])

    async def test_a_screen_of_another_ticket_is_left_alone(self) -> None:
        await self.open(5)
        self.assertEqual(await self.refresh(7, [9]), set())

    async def test_the_close_menu_stops_the_redraws(self) -> None:
        await self.open(5)
        callback = MagicMock(data="tkv:cl:5", answer=AsyncMock(), message=self.typed(None), bot=MagicMock(id=1))
        p1, p2, p3 = self.patches()
        with p1, p2, p3, patch.object(ticket_close, "safe_edit_text", AsyncMock()):
            async with self.Session() as session:
                await ticket_close.close_menu(callback, session, ADMIN, self.state)
        self.assertEqual(await self.refresh(5, [9]), set())

    async def test_a_screen_that_cannot_be_edited_falls_back_to_the_notice(self) -> None:
        await self.open(5)
        failing = MagicMock(id=1, edit_message_text=AsyncMock(
            side_effect=TelegramBadRequest(method=MagicMock(), message="message to edit not found")))
        self.assertEqual(await self.refresh(5, [9], failing), set())
        self.assertIsNone(ticket_live_screens.watching(1, 9, 5))

    async def test_a_screen_open_too_long_is_not_redrawn(self) -> None:
        await self.open(5)
        later = time.monotonic() + ticket_live_screens.LIVE_SECONDS + 1
        self.assertIsNone(ticket_live_screens.watching(1, 9, 5, now=later))


class LiveNoticeRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_chats_showing_the_screen_get_no_separate_notice(self) -> None:
        from app.services import notifications

        bot = MagicMock(id=1)
        with (
            patch.object(notifications, "_resolve_shop_reseller_id", AsyncMock(return_value=None)),
            patch.object(notifications, "notify_enabled", AsyncMock(return_value=True)),
            patch.object(notifications, "get_settings", return_value=SimpleNamespace(admin_ids=[9, 10])),
            patch.object(notifications, "refresh_screens", AsyncMock(return_value={9})) as refresh,
            patch.object(notifications, "_send_to_chats", AsyncMock(return_value=1)) as send,
        ):
            count = await notifications._dispatch_dual_notify(
                bot, AsyncMock(), "notify_new_ticket", "text", live_ticket_id=5)
        self.assertEqual(refresh.await_args.args[2:], (5, [9, 10]))
        self.assertEqual(send.await_args.args[1], [10])
        self.assertEqual(count, 2)


class StaffScreenLayoutTests(ScreenCase):
    async def test_close_is_red_and_the_buttons_go_two_to_a_row(self) -> None:
        async with self.Session() as session:
            ticket = await ticket_screen.get_ticket(session, 5)
            _screen, markup = await ticket_screen.build_screen(session, ticket, 0, viewer_tg=9)
        buttons = {b.callback_data: b for row in markup.inline_keyboard for b in row}
        self.assertEqual(buttons["tkv:cl:5"].style, "danger")
        self.assertTrue(all(len(row) <= 2 for row in markup.inline_keyboard))
