"""The customer's ticket conversation screen: rendering, access, sending, and staff answers arriving in it."""

from __future__ import annotations

import asyncio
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

from app.bot import album_batch
from app.bot.handlers import support_screen
from app.db.models import BotUser, Ticket, TicketMessage, TicketStatus
from app.services import notifications, ticket_live_screens
from app.services.notifications import NoticeCard
from app.services.ticket_answer_message import StaffAnswer
from app.services.ticket_conversation import render_customer_screen
from app.services.ticket_notices import withdraw_customer_notice
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP = 7
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
CUSTOMER_CHAT = 1001


def _message(mid: int, *, staff: bool = False, body: str = "x", internal: bool = False) -> TicketMessage:
    return TicketMessage(id=mid, ticket_id=5, sender_id=9 if staff else 1001, is_staff=staff, is_internal=internal,
                         body=body, created_at=NOW + timedelta(minutes=mid * 20))


class CustomerRenderTests(unittest.TestCase):
    def test_the_customer_never_sees_notes_or_staff_names(self) -> None:
        ticket = Ticket(id=5, user_id=1, subject="vpn", status="answered")
        screen = render_customer_screen(ticket, [
            _message(1, body="help"), _message(2, staff=True, body="done"),
            _message(3, staff=True, internal=True, body="secret-note"),
        ])
        self.assertIn("help", screen.text)
        self.assertIn("done", screen.text)
        self.assertIn("پشتیبانی", screen.text)
        self.assertNotIn("secret-note", screen.text)

    def test_hostile_text_is_escaped(self) -> None:
        ticket = Ticket(id=5, user_id=1, subject="<b>s</b>", status="open")
        screen = render_customer_screen(ticket, [_message(1, body="<a href='x'>y</a>")])
        self.assertNotIn("<a href", screen.text)
        self.assertNotIn("<b>s</b>", screen.text)

    def test_a_ticket_the_customer_cannot_write_to_has_no_compose_hint(self) -> None:
        ticket = Ticket(id=5, user_id=1, subject="s", status="closed")
        writable = render_customer_screen(ticket, [_message(1)], can_write=True).text
        closed = render_customer_screen(ticket, [_message(1)], can_write=False).text
        self.assertIn("✍️", writable)
        self.assertNotIn("✍️", closed)


class CustomerScreenCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=CUSTOMER_CHAT, referral_code="c1", full_name="Ali"),
                BotUser(id=2, telegram_id=2002, referral_code="c2", full_name="Other"),
            ])
            await session.flush()
            session.add_all([
                Ticket(id=5, user_id=1, subject="vpn", status="answered"),
                Ticket(id=6, user_id=1, subject="shop", status="open", reseller_id=SHOP),
            ])
            await session.flush()
            session.add(TicketMessage(ticket_id=5, sender_id=CUSTOMER_CHAT, is_staff=False, body="help"))
            session.add(TicketMessage(ticket_id=5, sender_id=9, is_staff=True, body="first-answer"))
            await session.commit()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=CUSTOMER_CHAT, user_id=CUSTOMER_CHAT))
        self.notify = AsyncMock()

    def tearDown(self) -> None:
        ticket_live_screens._screens.clear()
        super().tearDown()

    async def customer(self, user_id: int = 1) -> BotUser:
        async with self.Session() as session:
            return await session.get(BotUser, user_id)

    def bot(self) -> MagicMock:
        return MagicMock(id=1, delete_message=AsyncMock(), edit_message_text=AsyncMock(),
                         send_message=AsyncMock(return_value=SimpleNamespace(message_id=80)))

    async def open(self, ticket_id: int, user_id: int = 1, *, desk: int | None = None) -> MagicMock:
        message = MagicMock(spec=Message)
        message.message_id, message.text, message.photo, message.document = 40, "menu", None, None
        message.answer = AsyncMock(return_value=SimpleNamespace(message_id=41))
        callback = MagicMock(data=support_screen.screen_callback(ticket_id), answer=AsyncMock(), message=message)
        with patch.object(support_screen, "safe_edit_text", AsyncMock(return_value=True)):
            async with self.Session() as session:
                await support_screen.open_customer_screen(callback, session, await self.customer(user_id),
                                                          self.state, reseller_owner_id=desk)
        return callback

    def typed(self, text: str | None) -> MagicMock:
        message = MagicMock(spec=Message)
        message.text, message.message_id, message.caption = text, 50, None
        message.photo = message.document = message.media_group_id = None
        message.chat = SimpleNamespace(id=CUSTOMER_CHAT)
        message.bot = self.bot()
        message.answer = AsyncMock(return_value=SimpleNamespace(message_id=60))
        return message

    async def send(self, text: str | None) -> MagicMock:
        message = self.typed(text)
        with patch.object(support_screen, "notify_staff", self.notify):
            async with self.Session() as session:
                await support_screen.customer_screen_input(message, session, await self.customer(), self.state)
        return message

    async def customer_messages(self) -> list[str]:
        async with self.Session() as session:
            rows = await session.scalars(
                select(TicketMessage.body).where(TicketMessage.ticket_id == 5, TicketMessage.is_staff.is_(False))
                .order_by(TicketMessage.id))
            return list(rows)


class CustomerScreenAccessTests(CustomerScreenCase):
    async def test_the_customer_opens_their_ticket_and_can_type_into_it(self) -> None:
        await self.open(5)
        self.assertEqual(await self.state.get_state(), support_screen.CustomerTicketStates.focus.state)
        self.assertEqual(ticket_live_screens.watching(1, CUSTOMER_CHAT, 5, kind=ticket_live_screens.CUSTOMER)
                         .message_id, 40)

    async def test_another_customer_cannot_open_it(self) -> None:
        callback = await self.open(5, user_id=2)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertIsNone(await self.state.get_state())

    async def test_a_shop_ticket_does_not_open_in_another_desks_bot(self) -> None:
        callback = await self.open(6, desk=None)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        callback = await self.open(5, desk=SHOP)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))

    async def test_a_closed_ticket_past_its_reopen_window_takes_no_messages(self) -> None:
        async with self.Session() as session:
            ticket = await session.get(Ticket, 5)
            ticket.status = TicketStatus.CLOSED.value
            ticket.updated_at = datetime.now(timezone.utc) - timedelta(days=400)
            await session.commit()
        await self.open(5)
        self.assertIsNone(await self.state.get_state())


class CustomerScreenSendingTests(CustomerScreenCase):
    async def test_a_typed_message_joins_the_ticket_and_the_screen_moves_down(self) -> None:
        await self.open(5)
        message = await self.send("still broken")
        self.assertEqual(await self.customer_messages(), ["help", "still broken"])
        self.notify.assert_awaited_once()
        deleted = sorted(c.kwargs["message_id"] for c in message.bot.delete_message.await_args_list)
        self.assertEqual(deleted, [40, 50])
        self.assertIn("still broken", message.answer.await_args.args[0])
        live = ticket_live_screens.watching(1, CUSTOMER_CHAT, 5, kind=ticket_live_screens.CUSTOMER)
        self.assertEqual(live.message_id, 60)
        async with self.Session() as session:
            self.assertEqual((await session.get(Ticket, 5)).status, TicketStatus.OPEN.value)

    async def test_a_screen_left_open_too_long_files_nothing(self) -> None:
        await self.open(5)
        await self.state.update_data(at=time.time() - support_screen.IDLE_SECONDS - 1)
        await self.send("late")
        self.assertEqual(await self.customer_messages(), ["help"])
        self.assertIsNone(await self.state.get_state())
        self.notify.assert_not_awaited()

    async def test_cancel_leaves_the_screen(self) -> None:
        await self.open(5)
        with patch.object(support_screen.kb, "is_cancel_text", return_value=True):
            await self.send("انصراف")
        self.assertIsNone(await self.state.get_state())
        self.assertIsNone(ticket_live_screens.watching(1, CUSTOMER_CHAT, 5, kind=ticket_live_screens.CUSTOMER))


class StaffAnswerOnCustomerScreenTests(CustomerScreenCase):
    card = NoticeCard("💬", [])

    async def test_a_plain_answer_arrives_inside_the_open_screen(self) -> None:
        await self.open(5)
        bot = self.bot()
        async with self.Session() as session:
            sent, is_notice = await notifications._deliver_staff_answer(
                bot, session, CUSTOMER_CHAT, 5, subject="vpn", answer=StaffAnswer("first-answer"), card=self.card,
                markup=MagicMock())
        self.assertFalse(is_notice)
        self.assertEqual(sent.message_id, 80)
        self.assertIn("first-answer", bot.send_message.await_args.args[1])
        bot.delete_message.assert_awaited_once_with(CUSTOMER_CHAT, 40)
        self.assertEqual(ticket_live_screens.watching(1, CUSTOMER_CHAT, 5, kind=ticket_live_screens.CUSTOMER)
                         .message_id, 80)

    async def test_without_an_open_screen_the_answer_is_a_notice(self) -> None:
        bot = self.bot()
        with patch.object(notifications, "_send_card", AsyncMock(return_value=SimpleNamespace(message_id=90))):
            async with self.Session() as session:
                sent, is_notice = await notifications._deliver_staff_answer(
                    bot, session, CUSTOMER_CHAT, 5, subject="vpn", answer=None, card=self.card, markup=MagicMock())
        self.assertEqual((sent.message_id, is_notice), (90, True))
        bot.send_message.assert_not_awaited()

    async def test_a_file_answer_still_comes_as_its_own_message_and_the_screen_is_updated(self) -> None:
        await self.open(5)
        bot = self.bot()
        file_answer = StaffAnswer("see this", attachment=SimpleNamespace(kind="photo", file_id="f"))
        with patch.object(notifications, "send_staff_answer", AsyncMock(return_value=SimpleNamespace(message_id=91))):
            async with self.Session() as session:
                sent, is_notice = await notifications._deliver_staff_answer(
                    bot, session, CUSTOMER_CHAT, 5, subject="vpn", answer=file_answer, card=self.card,
                    markup=MagicMock())
        self.assertEqual((sent.message_id, is_notice), (91, True))
        self.assertEqual(bot.edit_message_text.await_args.kwargs["message_id"], 40)

    async def test_taking_an_answer_back_redraws_the_screen_instead_of_deleting_it(self) -> None:
        await self.open(5)
        bot = self.bot()
        async with self.Session() as session:
            await withdraw_customer_notice(bot, session, chat_id=CUSTOMER_CHAT, message_id=40, ticket_id=5)
        bot.delete_message.assert_not_awaited()
        self.assertEqual(bot.edit_message_text.await_args.kwargs["message_id"], 40)

    async def test_taking_back_an_answer_outside_the_screen_deletes_its_message(self) -> None:
        bot = self.bot()
        async with self.Session() as session:
            await withdraw_customer_notice(bot, session, chat_id=CUSTOMER_CHAT, message_id=77, ticket_id=5)
        bot.delete_message.assert_awaited_once()


class TicketButtonLayoutTests(CustomerScreenCase):
    async def test_the_customers_screen_has_a_red_close_beside_back(self) -> None:
        async with self.Session() as session:
            ticket = await session.get(Ticket, 5)
            await session.refresh(ticket, ["messages"])
            _screen, markup, _can = await support_screen.build_customer_screen(session, ticket, 0)
        [close, back] = markup.inline_keyboard[-1]
        self.assertEqual((close.callback_data, close.style), ("tkt:close:5", "danger"))
        self.assertEqual(back.callback_data, "support:list")

    def test_a_new_ticket_leads_to_itself_and_back_to_the_customers_tickets(self) -> None:
        from app.bot.handlers.support import ticket_created_markup

        [[view, tickets]] = ticket_created_markup(12).inline_keyboard
        self.assertEqual((view.callback_data, view.style), ("support:view:12", "success"))
        self.assertEqual(tickets.callback_data, "support:list")

    def test_buttons_go_two_to_a_row(self) -> None:
        from aiogram.types import InlineKeyboardButton

        from app.services.ticket_buttons import two_columns

        buttons = [InlineKeyboardButton(text=str(i), callback_data=str(i)) for i in range(5)]
        self.assertEqual([[b.text for b in row] for row in two_columns(buttons)], [["0", "1"], ["2", "3"], ["4"]])


class CustomerScreenFileTests(CustomerScreenCase):
    def photo(self) -> MagicMock:
        message = self.typed(None)
        message.caption = "screenshot"
        message.photo = [SimpleNamespace(file_id="photo-file", file_size=2048)]
        return message

    async def test_a_photo_joins_the_ticket_leaves_the_chat_and_gets_a_file_button(self) -> None:
        await self.open(5)
        message = self.photo()
        with patch.object(support_screen, "notify_staff", self.notify):
            async with self.Session() as session:
                await support_screen.customer_screen_input(message, session, await self.customer(), self.state)
        deleted = sorted(c.kwargs["message_id"] for c in message.bot.delete_message.await_args_list)
        self.assertEqual(deleted, [40, 50])
        async with self.Session() as session:
            saved = await session.scalar(select(TicketMessage).where(TicketMessage.attachment_file_id == "photo-file"))
        markup = message.answer.await_args.kwargs["reply_markup"]
        data = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn(support_screen.file_callback(saved.id), data)

    async def test_an_album_refreshes_the_screen_and_alerts_staff_once(self) -> None:
        await self.open(5)
        photos = []
        for index in range(3):
            photo = self.photo()
            photo.message_id = 50 + index
            photo.media_group_id = "album-1"
            photo.caption = "screenshot" if index == 0 else None
            photo.photo = [SimpleNamespace(file_id=f"photo-{index}", file_size=2048)]
            photos.append(photo)

        async def one(photo: MagicMock) -> None:
            async with self.Session() as session:
                await support_screen.customer_screen_input(photo, session, await self.customer(), self.state)

        with (
            patch.object(support_screen, "notify_staff", self.notify),
            patch.object(album_batch, "ALBUM_SETTLE_SECONDS", 0.2),
        ):
            await asyncio.gather(*(one(photo) for photo in photos))
        self.notify.assert_awaited_once()
        self.assertIn("۳ فایل", self.notify.await_args.kwargs["body"])
        self.assertEqual(sum(photo.answer.await_count for photo in photos), 1)
        deleted = sorted(c.kwargs["message_id"] for p in photos for c in p.bot.delete_message.await_args_list)
        self.assertEqual(deleted, [40, 50, 51, 52])
        async with self.Session() as session:
            files = await session.scalars(select(TicketMessage.attachment_file_id)
                                          .where(TicketMessage.attachment_file_id.like("photo-%")))
            self.assertEqual(sorted(files), ["photo-0", "photo-1", "photo-2"])
        self.assertEqual(album_batch._albums, {})

    async def _file(self, *, internal: bool = False, ticket_id: int = 5) -> int:
        async with self.Session() as session:
            held = TicketMessage(ticket_id=ticket_id, sender_id=CUSTOMER_CHAT, is_staff=internal, is_internal=internal,
                                 body="f", attachment_file_id="file-1", attachment_kind="photo")
            session.add(held)
            await session.commit()
            return int(held.id)

    async def _press(self, message_id: int, user_id: int = 1, *, desk: int | None = None) -> MagicMock:
        callback = MagicMock(data=support_screen.file_callback(message_id), answer=AsyncMock(),
                             from_user=SimpleNamespace(id=CUSTOMER_CHAT), bot=MagicMock(send_photo=AsyncMock(),
                                                                                         send_document=AsyncMock()))
        async with self.Session() as session:
            await support_screen.send_customer_file(callback, session, await self.customer(user_id),
                                                    reseller_owner_id=desk)
        return callback

    async def test_the_customer_gets_their_own_file_back(self) -> None:
        callback = await self._press(await self._file())
        callback.bot.send_photo.assert_awaited_once()
        self.assertEqual(callback.bot.send_photo.await_args.args[1], "file-1")

    async def test_the_opened_file_leads_back_to_its_ticket(self) -> None:
        callback = await self._press(await self._file())
        markup = callback.bot.send_photo.await_args.kwargs["reply_markup"]
        self.assertEqual([b.callback_data for row in markup.inline_keyboard for b in row],
                         [support_screen.screen_callback(5)])

    async def test_back_from_an_opened_file_draws_the_screen_and_removes_the_file(self) -> None:
        opened = MagicMock(spec=Message)
        opened.message_id, opened.text, opened.document = 70, None, None
        opened.photo = [SimpleNamespace(file_id="file-1")]
        opened.answer = AsyncMock(return_value=SimpleNamespace(message_id=71))
        opened.delete = AsyncMock()
        callback = MagicMock(data=support_screen.screen_callback(5), answer=AsyncMock(), message=opened)
        edit = AsyncMock(return_value=True)
        with patch.object(support_screen, "safe_edit_text", edit):
            async with self.Session() as session:
                await support_screen.open_customer_screen(callback, session, await self.customer(), self.state)
        edit.assert_not_awaited()
        opened.answer.assert_awaited_once()
        opened.delete.assert_awaited_once()
        live = ticket_live_screens.watching(1, CUSTOMER_CHAT, 5, kind=ticket_live_screens.CUSTOMER)
        self.assertEqual(live.message_id, 71)

    async def test_another_customer_a_staff_note_or_another_desk_gets_nothing(self) -> None:
        own = await self._file()
        for callback in (
            await self._press(own, user_id=2),
            await self._press(await self._file(internal=True)),
            await self._press(own, desk=SHOP),
            await self._press(await self._file(ticket_id=6)),
            await self._press(999999),
            await self._press(9999999999),
        ):
            callback.bot.send_photo.assert_not_awaited()
            callback.answer.assert_awaited_once()
            self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))


class CustomerRenderFileTests(unittest.TestCase):
    def test_the_screen_lists_the_files_but_never_a_staff_notes_file(self) -> None:
        ticket = Ticket(id=5, user_id=1, subject="s", status="open")
        shared = _message(1)
        shared.attachment_file_id, shared.attachment_kind = "f1", "photo"
        note = _message(2, staff=True, internal=True)
        note.attachment_file_id, note.attachment_kind = "f2", "document"
        screen = render_customer_screen(ticket, [shared, note])
        self.assertEqual([f.message_id for f in screen.files], [1])
