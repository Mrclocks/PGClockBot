"""Tags in the messages staff send: shop broadcasts, campaigns and direct messages, old rows included."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db.models import BotUser, BroadcastLog, ResellerProfile, TargetedCampaign, TicketMessage
from app.services.broadcast_queue import STATUS_DONE, STATUS_QUEUED
from app.services.broadcast_retry import queue_retry
from app.services.campaigns import clean_campaign_text, create_campaign
from app.services.group_message_text import LINKS_NOT_ALLOWED, outgoing_html, readable_text
from app.services.shop_broadcast import new_shop_request_key, queue_shop_broadcast
from app.services.users_quick import bulk_staff_dm, send_staff_dm
from tests.postgres_support import scoped_sync_engine
from tests.test_shop_broadcast import SHOP_A, SHOP_B, ShopBroadcastCase

ROOT = Path(__file__).resolve().parents[1]
LINK = '<a href="https://example.com/x">سایت</a>'


class TagCase(ShopBroadcastCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        profile = await self.session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == SHOP_B))
        profile.web_permissions = "broadcast,broadcast_links"
        await self.session.commit()

    async def queue(self, text: str, *, shop_id: int = SHOP_A) -> BroadcastLog:
        return await queue_shop_broadcast(
            self.session, shop_id=shop_id, text=text, created_by="s", request_key=new_shop_request_key()
        )


class ShopBroadcastTagTests(TagCase):
    async def test_a_message_queued_before_tags_worked_is_still_sent_as_typed(self) -> None:
        old = BroadcastLog(shop_id=SHOP_A, audience="all", text="1 < 2 <b>x</b>", total=3, status=STATUS_QUEUED)
        self.session.add(old)
        await self.session.commit()
        await self.run_all(old.id)
        self.assertEqual(set(self.bot.bodies), {"1 &lt; 2 &lt;b&gt;x&lt;/b&gt;"})

    async def test_a_resend_keeps_the_form_of_the_first_message(self) -> None:
        for is_html in (True, False):
            with self.subTest(is_html=is_html):
                log = BroadcastLog(
                    shop_id=SHOP_A, audience="all", text="<b>x</b>", is_html=is_html, total=3, status=STATUS_DONE, fail_count=1
                )
                self.session.add(log)
                await self.session.commit()
                with patch("app.services.broadcast_retry._count", AsyncMock(return_value=1)):
                    resend = await queue_retry(self.session, log.id, shop_id=SHOP_A, include_unknown=False, created_by="s")
                self.assertEqual(outgoing_html(resend), outgoing_html(log))

    async def test_only_a_shop_with_the_link_permission_hides_a_link_behind_words(self) -> None:
        with self.assertRaisesRegex(ValueError, LINKS_NOT_ALLOWED[:20]):
            await self.queue(LINK)
        self.assertEqual((await self.queue(LINK, shop_id=SHOP_B)).text, LINK)
        self.assertIsNone(await self.session.scalar(select(BroadcastLog).where(BroadcastLog.shop_id == SHOP_A)))

    async def test_broken_tags_are_refused_before_anything_is_queued(self) -> None:
        with self.assertRaisesRegex(ValueError, "بسته نشده"):
            await self.queue("<b>باز")
        self.assertIsNone(await self.session.scalar(select(BroadcastLog)))

    async def test_lists_show_the_words_without_tags(self) -> None:
        self.assertEqual(readable_text(await self.queue("<b>سلام</b> 1 < 2")), "سلام 1 < 2")
        self.assertEqual(readable_text(BroadcastLog(shop_id=SHOP_A, text="<b>x</b>", is_html=False)), "<b>x</b>")
        self.assertEqual(readable_text(BroadcastLog(shop_id=None, text="<b>x</b>", is_html=False)), "x")


class CampaignTagTests(TagCase):
    async def test_a_campaign_keeps_tags_and_follows_the_link_permission(self) -> None:
        async def campaign(shop_id: int, text: str) -> TargetedCampaign:
            return await create_campaign(self.session, shop_id=shop_id, audience="all", days=7, text=text, actor="s")

        self.assertEqual(outgoing_html(await campaign(SHOP_A, "<b>حراج</b> < ۱۰۰")), "<b>حراج</b> &lt; ۱۰۰")
        with self.assertRaises(ValueError):
            await campaign(SHOP_A, LINK)
        self.assertEqual(outgoing_html(await campaign(SHOP_B, LINK)), LINK)

    def test_an_earlier_campaign_is_sent_as_typed(self) -> None:
        self.assertEqual(outgoing_html(TargetedCampaign(text="<b>x", is_html=False)), "&lt;b&gt;x")

    def test_tags_alone_are_no_message(self) -> None:
        with self.assertRaises(ValueError):
            clean_campaign_text("<b> </b>")


class DirectMessageTagTests(TagCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sender = AsyncMock()
        opened = patch("app.services.reseller_bots.open_notify_bot_for_user", AsyncMock(return_value=(self.sender, False)))
        opened.start()
        self.addCleanup(opened.stop)
        self.customer = await self.session.get(BotUser, 3)

    async def test_formatting_reaches_the_customer_and_the_ticket(self) -> None:
        await send_staff_dm(self.session, self.customer, "<b>سلام</b> a<b", shop_id=SHOP_A, sender_tg=1)
        self.assertTrue(self.sender.send_message.await_args.args[1].endswith("<b>سلام</b> a&lt;b"))
        saved = await self.session.scalar(select(TicketMessage))
        self.assertEqual((saved.body, saved.body_html), ("سلام a<b", "<b>سلام</b> a&lt;b"))

    async def test_a_refused_text_opens_no_ticket(self) -> None:
        for text in (LINK, "<b>باز"):
            with self.subTest(text[:5]):
                with self.assertRaises(ValueError):
                    await send_staff_dm(self.session, self.customer, text, shop_id=SHOP_A)
                with self.assertRaises(ValueError):
                    await bulk_staff_dm(self.session, [self.customer], text, shop_id=SHOP_A)
        self.assertIsNone(await self.session.scalar(select(TicketMessage)))
        self.sender.send_message.assert_not_awaited()

    async def test_a_bulk_message_keeps_its_formatting(self) -> None:
        with patch("app.services.users_quick._BULK_SEND_DELAY", 0):
            stats = await bulk_staff_dm(self.session, [self.customer], "<i>تخفیف</i>", shop_id=SHOP_A)
        self.assertEqual(stats["ok"], 1)
        self.assertIn("<i>تخفیف</i>", self.sender.send_message.await_args.args[1])


class GroupMessageHtmlMigrationTests(unittest.TestCase):
    def test_upgrade_repeat_and_downgrade_keep_rows_and_mark_old_ones_plain(self) -> None:
        spec = importlib.util.spec_from_file_location("group_html", ROOT / "alembic/versions/0226_group_message_html.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            for table in migration.TABLES:
                conn.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, text TEXT)"))
                conn.execute(sa.text(f"INSERT INTO {table} VALUES (1, 'old')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                for table in migration.TABLES:
                    self.assertIs(conn.execute(sa.text(f"SELECT is_html FROM {table}")).scalar(), False)
                migration.downgrade()
                migration.downgrade()
                for table in migration.TABLES:
                    self.assertEqual(conn.execute(sa.text(f"SELECT * FROM {table}")).one(), (1, "old"))
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
