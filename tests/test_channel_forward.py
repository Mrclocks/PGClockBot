"""Channel posts sent by forwarding the staff member's own message, so its premium emoji stay in the channel.

The forward goes out once; its buttons go on the forward or, when Telegram will not edit a forward, on a short
message right under it, which later button changes then edit. A deleted source message fails the post with a
safe reason. In the bot, the switch is offered (off by default) for a message with premium emoji, the message is
kept, and turning it on previews the forward.
"""

from __future__ import annotations

import importlib.util
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import sqlalchemy as sa
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import ForwardMessage, SendMessage
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, MessageEntity, Update
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.bot.channel_post_confirm import FORWARD_OFF, FORWARD_ON, has_premium_emoji
from app.bot.handlers.channel_hub import CB_CARD
from app.bot.panel_history import panel_history
from app.db.models import BotUser, ChannelPost, ShopChannel
from app.services import channel_post_schedule as schedule
from app.services import channel_posts as posts
from app.services import shop_channels as channels
from app.services.message_buttons import ButtonInput, broadcast_buttons
from app.services.notifications import _send_to_chats
from tests.chat_sim import ChatSim, Shown
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.test_channel_posts import CHAT, FakeBot

STAFF_CHAT = 7001
SOURCE = (STAFF_CHAT, 55)
# FakeBot numbers messages from 501.
FIRST_FORWARD_ID = 501


def _bad_request(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message=text)


class ForwardingBot(FakeBot):
    """FakeBot that also forwards, and can refuse to edit a forward like Telegram may."""

    def __init__(self, *, edit_refused: bool = False, source_gone: bool = False) -> None:
        super().__init__()
        self.forwards: list[dict] = []
        # (chat, message) of each staff message removed after its forward went out.
        self.deleted: list[tuple[int, int]] = []
        self.edit_refused = edit_refused
        self.source_gone = source_gone

    async def forward_message(self, chat_id: int, *, from_chat_id: int, message_id: int, **kwargs: object):
        if self.source_gone:
            raise _bad_request("Bad Request: message to forward not found")
        self.next_message_id += 1
        self.forwards.append({"chat_id": chat_id, "from_chat_id": from_chat_id, "message_id": message_id})
        return SimpleNamespace(message_id=self.next_message_id)

    async def delete_message(self, chat_id: int, message_id: int, **kwargs: object) -> bool:
        self.deleted.append((chat_id, message_id))
        return True

    async def edit_message_reply_markup(self, **kwargs: object) -> bool:
        if self.edit_refused and kwargs.get("message_id") == FIRST_FORWARD_ID:
            raise _bad_request("Bad Request: message can't be edited")
        return await super().edit_message_reply_markup(**kwargs)


class ForwardServiceTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            row = ShopChannel(shop_key=0, chat_id=CHAT, title="c", username="mychan", status=channels.STATUS_ACTIVE,
                              can_post=True, can_edit=True)
            session.add(row)
            await session.commit()
            self.channel_id = row.id
            self.buttons = await broadcast_buttons(session, [ButtonInput("shop")], shop_id=None)

    async def publish(self, bot: FakeBot, **extra: object) -> ChannelPost:
        async with self.Session() as session:
            return await posts.publish_post(session, bot, shop_id=None, request=posts.PublishRequest(
                self.channel_id, "<tg-emoji emoji-id=\"1\">🔥</tg-emoji> سلام", buttons=self.buttons,
                forward_from=SOURCE, **extra,
            ))

    async def test_the_staff_message_is_forwarded_once_with_buttons_on_it(self) -> None:
        bot = ForwardingBot()
        post = await self.publish(bot, request_key="1" * 32)
        again = await self.publish(bot, request_key="1" * 32)
        self.assertEqual(bot.forwards, [{"chat_id": CHAT, "from_chat_id": STAFF_CHAT, "message_id": 55}])
        self.assertEqual(bot.sent, [])
        self.assertEqual((post.id, post.status, post.message_id, post.buttons_message_id), (again.id, "sent", 501, 501))
        self.assertEqual(bot.edits[0]["message_id"], 501)

    async def test_buttons_go_under_the_forward_when_telegram_will_not_edit_it(self) -> None:
        bot = ForwardingBot(edit_refused=True)
        post = await self.publish(bot)
        self.assertEqual(post.message_id, 501)
        self.assertEqual(len(bot.sent), 1)
        companion = bot.sent[0]
        self.assertEqual(companion["reply_parameters"].message_id, 501)
        self.assertIn("start=go_shop_", companion["reply_markup"].inline_keyboard[0][0].url)
        self.assertEqual(post.buttons_message_id, 502)
        async with self.Session() as session:
            await posts.change_post_buttons(session, bot, shop_id=None, post_id=post.id, buttons=None)
        self.assertEqual(bot.edits[-1]["message_id"], 502)

    async def test_a_deleted_source_message_fails_with_a_safe_reason(self) -> None:
        bot = ForwardingBot(source_gone=True)
        with self.assertRaises(ValueError) as caught:
            await self.publish(bot)
        self.assertEqual(str(caught.exception), posts.ERROR_MESSAGES[posts.ERROR_SOURCE_GONE])
        async with self.Session() as session:
            row = await session.scalar(select(ChannelPost))
        self.assertEqual((row.status, row.error), (posts.STATUS_FAILED, posts.ERROR_SOURCE_GONE))

    async def test_a_scheduled_forward_goes_out_when_due(self) -> None:
        bot = ForwardingBot()
        post = await self.publish(bot, send_after=datetime.now(timezone.utc) + timedelta(hours=1))
        self.assertEqual((post.status, bot.forwards), (posts.STATUS_SCHEDULED, []))

        @asynccontextmanager
        async def opener(_session, _shop_id):
            yield bot

        sent = await schedule.send_due_posts(self.Session, opener, now=datetime.now(timezone.utc) + timedelta(hours=2))
        self.assertEqual(sent, 1)
        self.assertEqual(len(bot.forwards), 1)


class PremiumDetectionTests(unittest.TestCase):
    def test_premium_emoji_in_text_or_caption_is_noticed(self) -> None:
        emoji = MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="1")
        bold = MessageEntity(type="bold", offset=0, length=2)
        self.assertTrue(has_premium_emoji(SimpleNamespace(entities=[emoji], caption_entities=None)))
        self.assertTrue(has_premium_emoji(SimpleNamespace(entities=None, caption_entities=[emoji])))
        self.assertFalse(has_premium_emoji(SimpleNamespace(entities=[bold], caption_entities=None)))


class ForwardInTheBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(STAFF_CHAT)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=1, telegram_id=STAFF_CHAT, referral_code="own", role="admin"))
            channel = ShopChannel(shop_key=0, chat_id=CHAT, title="کانال", status=channels.STATUS_ACTIVE,
                                  can_post=True, can_edit=True)
            session.add(channel)
            await session.commit()
            self.channel_id = channel.id
        original = self.sim.telegram.make_request

        async def make_request(bot, method, timeout=None):  # noqa: ASYNC109 - the fake session's signature
            if isinstance(method, ForwardMessage):
                self.sim.telegram.requests.append(method)
                return Message(message_id=900, date=datetime.now(timezone.utc), chat=Chat(id=CHAT, type="channel"))
            return await original(bot, method, timeout)

        self.sim.telegram.make_request = make_request

    async def type_with_premium_emoji(self) -> int:
        shown = Shown(next(self.sim.telegram.ids), False, "🔥 سلام")
        self.sim.telegram.messages[shown.message_id] = shown
        message = Message(
            message_id=shown.message_id, date=datetime.now(timezone.utc), chat=Chat(id=STAFF_CHAT, type="private"),
            from_user=self.sim.person, text="🔥 سلام",
            entities=[MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="5368324170671202286")],
        ).as_(self.sim.bot)
        await self.sim._feed(Update(update_id=next(self.sim.update_ids), message=message))
        return shown.message_id

    async def open_confirmation(self) -> int:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data=f"{CB_CARD}{self.channel_id}")]])
        await _send_to_chats(self.sim.bot, [STAFF_CHAT], "📣", markup=markup)
        await self.sim.tap("x")
        await self.sim.tap("پست جدید")
        source_id = await self.type_with_premium_emoji()
        await self.sim.tap("ارسال بدون دکمه")
        return source_id

    def forwards(self) -> list[ForwardMessage]:
        return [m for m in self.sim.telegram.requests if isinstance(m, ForwardMessage)]

    async def test_a_message_with_premium_emoji_is_sent_by_the_bot_by_default_and_explained(self) -> None:
        source_id = await self.open_confirmation()
        buttons = [text for m in self.sim.telegram.visible() for text in m.buttons()]
        self.assertIn(FORWARD_OFF, buttons)
        self.assertTrue(any("Forwarded from" in m.text for m in self.sim.telegram.visible()), "both ways are explained")
        self.assertFalse(self.sim.telegram.messages[source_id].deleted, "the source message must stay")
        await self.sim.tap("انتشار در کانال")
        self.assertFalse(self.forwards())
        to_channel = [m for m in self.sim.telegram.requests if isinstance(m, SendMessage) and m.chat_id == CHAT]
        self.assertEqual(len(to_channel), 1)
        self.assertIn('<tg-emoji emoji-id="5368324170671202286">', to_channel[0].text)

    async def test_the_switch_previews_the_forward_then_forwards_once(self) -> None:
        source_id = await self.open_confirmation()
        await self.sim.tap(FORWARD_OFF)
        self.assertIn(FORWARD_ON, [text for m in self.sim.telegram.visible() for text in m.buttons()])
        preview = self.forwards()
        self.assertEqual([(m.chat_id, m.from_chat_id, m.message_id) for m in preview], [(STAFF_CHAT, STAFF_CHAT, source_id)])
        await self.sim.tap("انتشار در کانال")
        forwards = self.forwards()[1:]
        self.assertEqual([(m.chat_id, m.from_chat_id, m.message_id) for m in forwards], [(CHAT, STAFF_CHAT, source_id)])
        async with self.sim.Session() as session:
            post = await session.scalar(select(ChannelPost))
        self.assertEqual((post.status, post.message_id, post.source_message_id), ("sent", 900, source_id))


class ForwardMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0148_channel_post_forward.py"
        spec = importlib.util.spec_from_file_location("m0148", path)
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        added = {"source_chat_id", "source_message_id", "buttons_message_id"}
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE channel_posts (id INTEGER PRIMARY KEY, token TEXT)"))
            conn.execute(sa.text("INSERT INTO channel_posts (id, token) VALUES (1, 'tok')"))
            for down in (False, False, True):
                with Operations.context(MigrationContext.configure(conn)):
                    (migration.downgrade if down else migration.upgrade)()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("channel_posts")}
                if not down:
                    self.assertTrue(added <= columns)
            self.assertFalse(added & columns)
            self.assertEqual(conn.execute(sa.text("SELECT token FROM channel_posts")).scalar(), "tok")


if __name__ == "__main__":
    unittest.main()
