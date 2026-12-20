"""A new channel post leaves no trace in the staff chat once its flow ends, and publishing returns to the card.

The typed post is temporary like every input; only a text with premium emoji, which «ارسال با فوروارد» may need,
stays until the flow ends: publishing, scheduling a bot-sent copy, or going back. A forward removes its source
message once it is in the channel, also when a scheduled post goes out later. The forwarded preview is temporary
too. After publishing, the confirmation turns into the channel's card with the outcome on top.
"""

from __future__ import annotations

import itertools
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiogram.methods import ForwardMessage, SendMessage
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, MessageEntity, Update
from sqlalchemy import select

from app.bot.channel_post_confirm import FORWARD_OFF
from app.bot.handlers.channel_compose import PUBLISHED
from app.bot.handlers.channel_hub import CB_CARD
from app.bot.panel_history import panel_history
from app.db.models import BotUser, ChannelPost, ShopChannel
from app.services import channel_post_schedule as schedule
from app.services import channel_posts as posts
from app.services import shop_channels as channels
from app.services.message_buttons import ButtonInput, broadcast_buttons
from app.services.notifications import _send_to_chats
from tests.chat_sim import ChatSim, Shown
from tests.postgres_support import PostgresTestCase
from tests.test_channel_forward import SOURCE, ForwardingBot
from tests.test_channel_posts import CHAT

STAFF_CHAT = 7002
PREMIUM_ID = "5368324170671202286"


class _ComposeFlow(unittest.IsolatedAsyncioTestCase):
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
            channel = ShopChannel(shop_key=0, chat_id=CHAT, title="کانال", username="mychan",
                                  status=channels.STATUS_ACTIVE, can_post=True, can_edit=True)
            session.add(channel)
            await session.commit()
            self.channel_id = channel.id
        self._forward_ids = itertools.count(900)
        original = self.sim.telegram.make_request

        async def make_request(bot, method, timeout=None):  # noqa: ASYNC109 - the fake session's signature
            if isinstance(method, SendMessage) and int(method.chat_id) == CHAT:
                # The post itself goes to the channel, not to the staff chat the simulator shows.
                self.sim.telegram.requests.append(method)
                chat = Chat(id=CHAT, type="channel")
                return Message(message_id=next(self._forward_ids), date=datetime.now(timezone.utc), chat=chat).as_(bot)
            if not isinstance(method, ForwardMessage):
                return await original(bot, method, timeout)
            self.sim.telegram.requests.append(method)
            message_id = next(self._forward_ids)
            if int(method.chat_id) == STAFF_CHAT:
                # The preview lands in the staff chat, where it can be seen and deleted.
                self.sim.telegram.messages[message_id] = Shown(message_id, True, "[forwarded preview]")
            chat = Chat(id=int(method.chat_id), type="private" if int(method.chat_id) == STAFF_CHAT else "channel")
            return Message(message_id=message_id, date=datetime.now(timezone.utc), chat=chat).as_(bot)

        self.sim.telegram.make_request = make_request

    async def open_new_post(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data=f"{CB_CARD}{self.channel_id}")]])
        await _send_to_chats(self.sim.bot, [STAFF_CHAT], "📣", markup=markup)
        await self.sim.tap("x")
        await self.sim.tap("پست جدید")

    async def type_post(self, text: str, *, premium: bool) -> int:
        shown = Shown(next(self.sim.telegram.ids), False, text)
        self.sim.telegram.messages[shown.message_id] = shown
        entities = [MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id=PREMIUM_ID)] if premium else None
        message = Message(
            message_id=shown.message_id, date=datetime.now(timezone.utc), chat=Chat(id=STAFF_CHAT, type="private"),
            from_user=self.sim.person, text=text, entities=entities,
        ).as_(self.sim.bot)
        await self.sim._feed(Update(update_id=next(self.sim.update_ids), message=message))
        return shown.message_id

    async def reach_confirmation(self, text: str, *, premium: bool) -> int:
        await self.open_new_post()
        source_id = await self.type_post(text, premium=premium)
        await self.sim.tap("ارسال بدون دکمه")
        return source_id

    def is_deleted(self, message_id: int) -> bool:
        return self.sim.telegram.messages[message_id].deleted

    def screen_now(self) -> Shown:
        """The newest message in the chat: the panel the step left on screen."""
        return self.sim.telegram.visible()[-1]

    def previews(self, text: str) -> list[Shown]:
        return [m for m in self.sim.telegram.messages.values() if m.from_bot and m.text == text]


class TypedPostCleanupTests(_ComposeFlow):
    async def test_a_plain_post_is_tidied_away_and_publishing_returns_to_the_card(self) -> None:
        source_id = await self.reach_confirmation("سلام کانال", premium=False)
        self.assertTrue(self.is_deleted(source_id), "a plain typed post goes like any input")
        previews = self.previews("سلام کانال")
        self.assertEqual(len(previews), 1)
        await self.sim.tap("انتشار در کانال")
        self.assertTrue(previews[0].deleted, "the preview left with the confirmation")
        self.assertFalse(any(not m.from_bot for m in self.sim.telegram.visible()), self.sim.screen())
        card = self.screen_now()
        self.assertIn(PUBLISHED, card.text)
        self.assertIn("📝 پست جدید", card.buttons(), "the card is the screen after publishing")
        self.assertIn("🔗 مشاهدهٔ پست", card.buttons())

    async def test_a_premium_post_sent_by_the_bot_stays_until_published_then_goes(self) -> None:
        source_id = await self.reach_confirmation("🔥 سلام", premium=True)
        self.assertFalse(self.is_deleted(source_id), "forwarding may still need it")
        await self.sim.tap("انتشار در کانال")
        self.assertTrue(self.is_deleted(source_id))
        self.assertFalse(any(isinstance(m, ForwardMessage) and m.chat_id == CHAT for m in self.sim.telegram.requests))

    async def test_a_forwarded_post_and_its_preview_leave_the_chat_once_it_is_out(self) -> None:
        source_id = await self.reach_confirmation("🔥 سلام", premium=True)
        await self.sim.tap(FORWARD_OFF)
        previews = [mid for mid, m in self.sim.telegram.messages.items() if m.text == "[forwarded preview]"]
        self.assertEqual(len(previews), 1)
        await self.sim.tap("انتشار در کانال")
        async with self.sim.Session() as session:
            post = await session.scalar(select(ChannelPost))
        self.assertEqual((post.status, post.source_message_id), ("sent", source_id))
        self.assertTrue(self.is_deleted(source_id))
        self.assertTrue(self.is_deleted(previews[0]))
        self.assertIn(PUBLISHED, self.screen_now().text)

    async def test_going_back_from_the_confirmation_lets_a_premium_post_go(self) -> None:
        source_id = await self.reach_confirmation("🔥 سلام", premium=True)
        await self.sim.tap("بازگشت")
        self.assertTrue(self.is_deleted(source_id))
        self.assertIn("📝 پست جدید", self.screen_now().buttons())

    async def test_a_scheduled_forward_keeps_its_source_and_returns_to_the_card(self) -> None:
        source_id = await self.reach_confirmation("🔥 سلام", premium=True)
        await self.sim.tap(FORWARD_OFF)
        await self.sim.tap("زمان‌بندی")
        await self.sim.tap("یک ساعت بعد")
        self.assertFalse(self.is_deleted(source_id), "the delivery forwards it later")
        panel = self.screen_now()
        self.assertIn("زمان‌بندی شد", panel.text)
        self.assertIn("📝 پست جدید", panel.buttons())


class ForwardSourceRemovalTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            row = ShopChannel(shop_key=0, chat_id=CHAT, title="c", username="mychan", status=channels.STATUS_ACTIVE,
                              can_post=True, can_edit=True)
            session.add(row)
            await session.commit()
            self.channel_id = row.id
            self.buttons = await broadcast_buttons(session, [ButtonInput("shop")], shop_id=None)

    async def publish(self, bot: ForwardingBot, **extra: object) -> ChannelPost:
        async with self.Session() as session:
            return await posts.publish_post(session, bot, shop_id=None, request=posts.PublishRequest(
                self.channel_id, "سلام", buttons=self.buttons, forward_from=SOURCE, **extra,
            ))

    async def test_a_scheduled_forward_removes_its_source_once_it_goes_out(self) -> None:
        bot = ForwardingBot()
        await self.publish(bot, send_after=datetime.now(timezone.utc) + timedelta(hours=1))
        self.assertEqual(bot.deleted, [], "nothing goes before the post is out")

        @asynccontextmanager
        async def opener(_session, _shop_id):
            yield bot

        await schedule.send_due_posts(self.Session, opener, now=datetime.now(timezone.utc) + timedelta(hours=2))
        self.assertEqual(bot.deleted, [SOURCE])

    async def test_a_forward_sent_now_removes_its_source_once(self) -> None:
        bot = ForwardingBot()
        await self.publish(bot, request_key="2" * 32)
        await self.publish(bot, request_key="2" * 32)
        self.assertEqual(bot.deleted, [SOURCE], "a repeated request neither forwards nor deletes again")

    async def test_a_failed_forward_leaves_the_source_alone(self) -> None:
        bot = ForwardingBot(source_gone=True)
        with self.assertRaises(ValueError):
            await self.publish(bot)
        self.assertEqual(bot.deleted, [])

    async def test_a_source_telegram_will_not_delete_does_not_fail_the_post(self) -> None:
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import DeleteMessage

        bot = ForwardingBot()

        async def refuse(chat_id: int, message_id: int, **kwargs: object) -> bool:
            raise TelegramBadRequest(method=DeleteMessage(chat_id=chat_id, message_id=message_id),
                                     message="Bad Request: message can't be deleted")

        bot.delete_message = refuse
        post = await self.publish(bot)
        self.assertEqual(post.status, posts.STATUS_SENT)


class PublishOutcomeTests(unittest.TestCase):
    def test_the_outcome_line_and_link(self) -> None:
        from app.bot.handlers.channel_compose import publish_outcome

        channel = SimpleNamespace(username="mychan", chat_id=CHAT)
        sent = SimpleNamespace(status=posts.STATUS_SENT, send_after=None, message_id=12, error=None)
        notice, link = publish_outcome(sent, channel)
        self.assertEqual(notice, PUBLISHED)
        self.assertEqual(link, "https://t.me/mychan/12")
        missing = SimpleNamespace(status=posts.STATUS_SENT, send_after=None, message_id=12, error=posts.ERROR_BUTTONS_MISSING)
        self.assertIn(posts.ERROR_MESSAGES[posts.ERROR_BUTTONS_MISSING], publish_outcome(missing, channel)[0])
        later = SimpleNamespace(status=posts.STATUS_SCHEDULED, send_after=datetime.now(timezone.utc), message_id=None, error=None)
        self.assertEqual(publish_outcome(later, channel)[1], None)


if __name__ == "__main__":
    unittest.main()
