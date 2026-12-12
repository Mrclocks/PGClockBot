"""Customer ticket attachments: checked by the desk's rules, kept as a file id, shown only to that ticket's staff."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import sqlalchemy as sa
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import ticket_access
from app.bot.handlers import support, ticket_actions, ticket_screen
from app.bot.handlers.support import SupportStates
from app.db.models import BotUser, Ticket, TicketMessage
from app.services.customer_support import SupportError, check_attachment, customer_ticket_thread
from app.services.ticket_attachments import attachment_media
from app.services.ticket_rules import DEFAULT_RULES, ticket_rules
from app.services.tickets import TicketAttachment
from app.services.users import clear_settings_cache
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
MB = 1024 * 1024


def _photo_message(caption: str | None = "خطا") -> MagicMock:
    message = MagicMock(text=None, caption=caption, document=None, chat=MagicMock(id=1001), message_id=3)
    message.photo = [SimpleNamespace(file_id="small", file_size=10), SimpleNamespace(file_id="PHOTO-ID", file_size=200_000)]
    message.answer = AsyncMock()
    message.bot = AsyncMock()
    return message


def _document_message(mime: str, size: int = 1000) -> MagicMock:
    message = MagicMock(text=None, caption=None, photo=None, chat=MagicMock(id=1001), message_id=3)
    message.document = SimpleNamespace(file_id="DOC-ID", mime_type=mime, file_name="x.html", file_size=size)
    message.answer = AsyncMock()
    message.bot = AsyncMock()
    return message


class AttachmentRuleTests(unittest.TestCase):
    def test_kind_size_and_switch_are_enforced(self) -> None:
        check_attachment(TicketAttachment("f", "photo", None, MB), DEFAULT_RULES)
        check_attachment(None, ticket_rules({"ticket_attachments_enabled": "0"}))
        cases = [
            (TicketAttachment("f", "other", "a.html", 10), DEFAULT_RULES),
            (TicketAttachment("f", "document", "a.pdf", 6 * MB), DEFAULT_RULES),
            (TicketAttachment("f", "photo", None, 10), ticket_rules({"ticket_attachments_enabled": "0"})),
        ]
        for attachment, rules in cases:
            with self.subTest(kind=attachment.kind), self.assertRaises(SupportError):
                check_attachment(attachment, rules)
        check_attachment(TicketAttachment("f", "document", "a.pdf", 15 * MB), ticket_rules({"ticket_attachment_max_mb": "20"}))

    def test_a_download_never_takes_its_type_from_the_customers_file_name(self) -> None:
        self.assertEqual(attachment_media("photo", "evil.html"), ("image/jpeg", "jpg"))
        self.assertEqual(attachment_media("document", "report.PDF"), ("application/pdf", "pdf"))
        self.assertEqual(attachment_media("document", "page.html"), ("application/octet-stream", "bin"))
        self.assertEqual(attachment_media("document", None), ("application/octet-stream", "bin"))


class BotAttachmentCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.commit()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1001, user_id=1001))
        for target in ("app.bot.menu_nav.restore_main_reply", "app.services.notifications.notify_new_ticket"):
            patcher = patch(target, AsyncMock(return_value=1))
            patcher.start()
            self.addCleanup(patcher.stop)

    async def open_with(self, message: MagicMock) -> None:
        await self.state.set_state(SupportStates.body)
        await self.state.update_data(subject="اتصال")
        async with self.Session() as session:
            await support.support_body(message, self.state, session, await session.get(BotUser, 1))

    async def messages(self) -> list[TicketMessage]:
        async with self.Session() as session:
            return list(await session.scalars(select(TicketMessage)))


class BotAttachmentTests(BotAttachmentCase):
    async def test_a_photo_with_a_caption_opens_the_ticket_with_the_file_id(self) -> None:
        await self.open_with(_photo_message())
        [message] = await self.messages()
        self.assertEqual((message.body, message.attachment_file_id, message.attachment_kind), ("خطا", "PHOTO-ID", "photo"))
        async with self.Session() as session:
            thread = await customer_ticket_thread(session, 1, message.ticket_id, shop_id=None, rules=DEFAULT_RULES)
        self.assertTrue(thread["messages"][0]["attachment"])
        self.assertNotIn("PHOTO-ID", str(thread), "the customer view never carries the file id")

    async def test_an_unsafe_file_keeps_the_prompt_and_writes_nothing(self) -> None:
        message = _document_message("text/html")
        await self.open_with(message)
        message.answer.assert_awaited_once()
        self.assertEqual(await self.messages(), [])
        self.assertEqual(await self.state.get_state(), SupportStates.body.state)

    async def test_staff_get_the_file_and_the_customer_cannot(self) -> None:
        await self.open_with(_photo_message())
        [message] = await self.messages()
        callback = MagicMock(data=f"tkt:att:{message.id}", answer=AsyncMock(), bot=AsyncMock(),
                             from_user=SimpleNamespace(id=9))
        async with self.Session() as session:
            with patch.object(ticket_access, "is_platform_admin", return_value=False):
                await ticket_actions.tkt_attachment(callback, session, await session.get(BotUser, 1))
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        callback.bot.send_photo.assert_not_awaited()
        async with self.Session() as session:
            with patch.object(ticket_access, "is_platform_admin", return_value=True):
                await ticket_actions.tkt_attachment(callback, session, BotUser(id=99, telegram_id=9, referral_code="a"))
        callback.bot.send_photo.assert_awaited_once()
        self.assertEqual(callback.bot.send_photo.await_args.args[1], "PHOTO-ID")
        markup = callback.bot.send_photo.await_args.kwargs["reply_markup"]
        self.assertEqual([b.callback_data for row in markup.inline_keyboard for b in row],
                         [ticket_screen.screen_callback(message.ticket_id)])


class AttachmentWebTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.flush()
            session.add(Ticket(id=5, user_id=1, subject="vpn", status="open"))
            await session.flush()
            session.add(TicketMessage(id=50, ticket_id=5, sender_id=1001, body="عکس", attachment_file_id="F",
                                      attachment_kind="document", attachment_name="page.html", attachment_size=10))
            await session.commit()

    async def test_owner_downloads_as_an_attachment_only(self) -> None:
        with patch("app.api.panel_tickets_pages.download_ticket_attachment", AsyncMock(return_value=b"<script>")):
            response = await self.call(OWNER_SESSION, "GET", "/tickets/bot/5/attachment/50")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment;", response.headers["content-disposition"])
        self.assertIn(".bin", response.headers["content-disposition"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["content-type"], "application/octet-stream")

    async def test_a_shop_cannot_download_a_platform_tickets_file(self) -> None:
        download = AsyncMock(return_value=b"x")
        with patch("app.api.panel_tickets_pages.download_ticket_attachment", download):
            response = await self.call({**SHOP_SESSION, "permissions": ["tickets"]}, "GET", "/tickets/bot/5/attachment/50")
        self.assertIn(response.status_code, (403, 404))
        download.assert_not_awaited()


class AttachmentMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        spec = importlib.util.spec_from_file_location("att_migration", ROOT / "alembic/versions/0152_ticket_attachments.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE ticket_messages (id INTEGER PRIMARY KEY, body TEXT)"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("ticket_messages")}
            self.assertIn("attachment_file_id", columns)
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertNotIn("attachment_file_id", {c["name"] for c in sa.inspect(conn).get_columns("ticket_messages")})


class RichTicketThreadTests(BotAttachmentCase):
    async def view(self, ticket_id: int, ui: dict) -> MagicMock:
        callback = MagicMock(data=f"support:view:{ticket_id}", answer=AsyncMock(), message=MagicMock())
        with (patch.object(support, "get_all_settings", AsyncMock(return_value=ui)),
              patch.object(support, "safe_edit_text", AsyncMock()) as shown,
              patch("app.bot.handlers.support_screen.show_customer_screen", AsyncMock()) as asked):
            async with self.Session() as session:
                await support.support_view(callback, session, await session.get(BotUser, 1), self.state)
        return shown, asked

    async def test_off_by_default_the_ticket_opens_as_its_conversation_screen(self) -> None:
        await self.open_with(_photo_message("<b>x</b>"))
        [message] = await self.messages()
        shown, asked = await self.view(message.ticket_id, {})
        asked.assert_awaited_once()
        shown.assert_not_awaited()

    async def test_on_the_thread_is_rich_with_a_reply_button_and_no_internal_notes(self) -> None:
        await self.open_with(_photo_message("<b>x</b>"))
        [message] = await self.messages()
        async with self.Session() as session:
            session.add(TicketMessage(ticket_id=message.ticket_id, sender_id=9, is_staff=True, is_internal=True, body="secret"))
            await session.commit()
        shown, asked = await self.view(message.ticket_id, {"rich_ticket_thread": "1"})
        asked.assert_not_awaited()
        rich = shown.await_args.kwargs["rich_message"].model_dump_json()
        self.assertIn("<b>x</b>", rich, "rich text is plain, shown as written")
        self.assertNotIn("secret", rich)
        buttons = [b.callback_data for row in shown.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertIn(f"support:rep:{message.ticket_id}", buttons)

    async def test_the_reply_button_checks_the_customer_and_the_desk(self) -> None:
        await self.open_with(_photo_message())
        [message] = await self.messages()
        callback = MagicMock(data=f"support:rep:{message.ticket_id}", answer=AsyncMock(), message=MagicMock())
        with patch("app.bot.nav_input.ask_text", AsyncMock()) as asked:
            async with self.Session() as session:
                await support.start_rich_thread_reply(callback, session, await session.get(BotUser, 1), self.state,
                                                  reseller_owner_id=7)
        asked.assert_not_awaited()
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
