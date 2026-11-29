"""Channel button modes, Mini App buttons, scheduled posts and unapproved-channel expiry.

Tap mode counts every tap within the bot's tenant and answers with the bot link; a tap never creates a customer
or writes into the channel. Scheduled posts are sent once when due, can be cancelled, and fail instead of posting
into a channel that lost the bot's rights. Channels nobody approved are dropped after a week.
"""

from __future__ import annotations

import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import CallbackQuery, Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update, User
from sqlalchemy import func, select

from app.bot.handlers import channel_events
from app.bot.middlewares import is_channel_post_tap
from app.db.models import BotUser, ChannelPost, ChannelPostTap, ShopChannel
from app.services import channel_post_schedule as schedule
from app.services import channel_post_stats as stats
from app.services import channel_posts as posts
from app.services import shop_channels as channels
from app.services.message_buttons import (
    KIND_MINIAPP,
    ButtonInput,
    ButtonRules,
    ButtonSpec,
    broadcast_buttons,
    build_keyboard,
    make_button,
)
from app.services.share_links import MODE_TAP, parse_tap, share_keyboard, tap_keyboard
from tests.chat_sim import ChatSim
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_channel_posts import CHAT, OTHER_SHOP, SHOP, FakeBot

TOKEN = "abcdefabcd"


class TapKeyboardTests(unittest.TestCase):
    def test_screen_buttons_report_taps_and_links_stay_links(self) -> None:
        buttons = [ButtonSpec("screen", "", "shop"), ButtonSpec("url", "سایت", "https://example.com"),
                   ButtonSpec(KIND_MINIAPP, "📱 مینی‌اپ", "miniapp")]
        rows = tap_keyboard(buttons, None, bot_username="shop_bot", post_id=42, token=TOKEN)
        flat = [b for row in rows for b in row]
        self.assertEqual(flat[0].callback_data, "chp:42:0")
        self.assertEqual(flat[1].url, "https://example.com")
        self.assertEqual(flat[2].url, f"https://t.me/shop_bot?startapp={TOKEN}")

    def test_hostile_tap_data_is_refused(self) -> None:
        self.assertEqual(parse_tap("chp:42:1"), (42, 1))
        for raw in ("chp:0:1", "chp:x:1", "chp:1:22", "chp:1", "nto:chp:1:1", None, "chp:-1:0"):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_tap(raw))

    def test_tap_from_a_channel_is_recognised(self) -> None:
        def update(chat_type: str) -> Update:
            message = Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=CHAT, type=chat_type))
            callback = CallbackQuery(id="1", from_user=User(id=5, is_bot=False, first_name="a"), chat_instance="c",
                                     message=message, data="chp:1:0")
            return Update(update_id=1, callback_query=callback)

        self.assertTrue(is_channel_post_tap(update("channel")))
        self.assertFalse(is_channel_post_tap(update("private")))


class MiniAppButtonTests(unittest.TestCase):
    def test_a_mini_app_button_needs_the_senders_mini_app(self) -> None:
        with self.assertRaises(ValueError):
            make_button(ButtonInput("miniapp"), ButtonRules())
        spec = make_button(ButtonInput("miniapp"), ButtonRules(miniapp_url="https://panel.example/miniapp/"))
        self.assertEqual(spec.kind, KIND_MINIAPP)
        rows = build_keyboard([spec], miniapp_url="https://panel.example/miniapp/")
        self.assertEqual(rows[0][0].web_app.url, "https://panel.example/miniapp/")
        self.assertEqual(build_keyboard([spec]), [])
        shared = share_keyboard([spec], None, bot_username="shop_bot")
        self.assertEqual(shared[0][0].url, "https://t.me/shop_bot?startapp")


class _ChannelCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)

    async def channel(self, *, shop_key: int = 0, mode: str = "link", status: str = channels.STATUS_ACTIVE,
                      created_at: datetime | None = None, chat_id: int = CHAT) -> ShopChannel:
        async with self.Session() as session:
            row = ShopChannel(shop_key=shop_key, chat_id=chat_id, title="c", username="mychan", status=status,
                              can_post=True, can_edit=True, button_mode=mode)
            if created_at is not None:
                row.created_at = created_at
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def buttons(self, *items: ButtonInput, shop_id: int | None = None) -> str | None:
        async with self.Session() as session:
            return await broadcast_buttons(session, list(items), shop_id=shop_id)


class TapModeTests(_ChannelCase):
    async def test_a_tap_mode_post_counts_every_tap_and_each_person_once(self) -> None:
        channel = await self.channel(mode=MODE_TAP)
        bot = FakeBot()
        buttons = await self.buttons(ButtonInput("shop"))
        async with self.Session() as session:
            post = await posts.publish_post(session, bot, shop_id=None,
                                            request=posts.PublishRequest(channel.id, "x", buttons=buttons))
        button = bot.sent[0]["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(button.callback_data, f"chp:{post.id}:0")
        async with self.Session() as session:
            for telegram_id in (11, 11, 12):
                tap = await stats.record_tap(session, shop_id=None, post_id=post.id, index=0, telegram_id=telegram_id)
                self.assertEqual(tap.token, post.token)
            numbers = (await stats.post_stats(session, None, [post.id]))[post.id]
        self.assertEqual((numbers.taps, numbers.tappers), (3, 2))

    async def test_another_tenants_or_a_forged_tap_counts_nothing(self) -> None:
        channel = await self.channel(shop_key=SHOP, mode=MODE_TAP)
        bot = FakeBot()
        buttons = await self.buttons(ButtonInput("shop"), shop_id=SHOP)
        async with self.Session() as session:
            post = await posts.attach_buttons(session, bot, shop_id=SHOP, channel_id=channel.id, message_id=9, buttons=buttons)
            self.assertIsNone(await stats.record_tap(session, shop_id=OTHER_SHOP, post_id=post.id, index=0, telegram_id=1))
            self.assertIsNone(await stats.record_tap(session, shop_id=None, post_id=post.id, index=0, telegram_id=1))
            self.assertIsNone(await stats.record_tap(session, shop_id=SHOP, post_id=post.id, index=5, telegram_id=1))
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChannelPostTap)), 0)
            self.assertEqual((await session.get(ChannelPost, post.id, populate_existing=True)).taps, 0)

    async def test_the_tap_handler_answers_with_the_bot_link(self) -> None:
        channel = await self.channel(mode=MODE_TAP)
        bot = FakeBot()
        buttons = await self.buttons(ButtonInput("support"))
        async with self.Session() as session:
            post = await posts.attach_buttons(session, bot, shop_id=None, channel_id=channel.id, message_id=3, buttons=buttons)
        callback = SimpleNamespace(data=f"chp:{post.id}:0", from_user=SimpleNamespace(id=77), answer=AsyncMock())
        async with self.Session() as session:
            await channel_events.on_post_tap(callback, bot, session)
        self.assertEqual(callback.answer.await_args.kwargs["url"], f"https://t.me/shop_test_bot?start=go_support_{post.token}")
        forged = SimpleNamespace(data="chp:999999:0", from_user=SimpleNamespace(id=77), answer=AsyncMock())
        async with self.Session() as session:
            await channel_events.on_post_tap(forged, bot, session)
        self.assertTrue(forged.answer.await_args.kwargs.get("show_alert"))

    async def test_switching_the_mode_is_scoped_and_checked(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await channels.set_button_mode(session, SHOP, channel.id, "everything")
            self.assertFalse(await channels.set_button_mode(session, OTHER_SHOP, channel.id, MODE_TAP))
            self.assertTrue(await channels.set_button_mode(session, SHOP, channel.id, MODE_TAP))


class ChannelTapInTheBotTests(unittest.IsolatedAsyncioTestCase):
    """A tap under a channel post, through the real dispatcher: no customer is made and nothing is posted."""

    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6201, name="Reader")
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            channel = ShopChannel(shop_key=0, chat_id=CHAT, title="c", status=channels.STATUS_ACTIVE, button_mode=MODE_TAP)
            session.add(channel)
            await session.flush()
            post = ChannelPost(shop_key=0, channel_id=channel.id, kind="published", message_id=5, token=TOKEN,
                               status="sent", buttons='[{"k": "screen", "l": "", "t": "shop", "s": ""}]')
            session.add(post)
            await session.commit()
            self.post_id = post.id

    async def test_a_reader_tap_is_counted_and_opens_the_bot(self) -> None:
        message = Message(
            message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=CHAT, type="channel"),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="chp:1:0")]]),
        ).as_(self.sim.bot)
        callback = CallbackQuery(id="t1", from_user=self.sim.person, chat_instance="c", message=message,
                                 data=f"chp:{self.post_id}:0")
        await self.sim._feed(Update(update_id=1, callback_query=callback))
        answers = [m for m in self.sim.telegram.requests if isinstance(m, AnswerCallbackQuery)]
        self.assertEqual(answers[-1].url, f"https://t.me/pgclock_test_bot?start=go_shop_{TOKEN}")
        self.assertFalse([m for m in self.sim.telegram.requests if isinstance(m, SendMessage)])
        async with self.sim.Session() as session:
            self.assertIsNone(await session.scalar(select(BotUser).where(BotUser.telegram_id == 6201)))
            self.assertEqual((await session.get(ChannelPost, self.post_id)).taps, 1)


class ScheduledPostTests(_ChannelCase):
    def opener(self, bot: FakeBot):
        @asynccontextmanager
        async def open_bot(_session, _shop_id):
            yield bot

        return open_bot

    async def schedule(self, channel: ShopChannel, bot: FakeBot, *, key: str = "a" * 32) -> ChannelPost:
        async with self.Session() as session:
            return await posts.publish_post(
                session, bot, shop_id=None,
                request=posts.PublishRequest(channel.id, "بعداً", request_key=key,
                                             send_after=datetime.now(timezone.utc) + timedelta(hours=1)),
            )

    async def test_a_scheduled_post_waits_then_goes_out_once(self) -> None:
        channel = await self.channel()
        bot = FakeBot()
        post = await self.schedule(channel, bot)
        self.assertEqual(post.status, posts.STATUS_SCHEDULED)
        self.assertEqual(bot.sent, [])
        self.assertEqual(await schedule.send_due_posts(self.Session, self.opener(bot)), 0)
        later = datetime.now(timezone.utc) + timedelta(hours=2)
        self.assertEqual(await schedule.send_due_posts(self.Session, self.opener(bot), now=later), 1)
        self.assertEqual(await schedule.send_due_posts(self.Session, self.opener(bot), now=later), 0)
        self.assertEqual(len(bot.sent), 1)
        async with self.Session() as session:
            self.assertEqual((await session.get(ChannelPost, post.id)).status, posts.STATUS_SENT)

    async def test_a_cancelled_post_is_never_sent_and_another_shop_cannot_cancel(self) -> None:
        channel = await self.channel()
        bot = FakeBot()
        post = await self.schedule(channel, bot)
        async with self.Session() as session:
            self.assertFalse(await schedule.cancel_scheduled(session, SHOP, post.id))
            self.assertTrue(await schedule.cancel_scheduled(session, None, post.id))
            self.assertFalse(await schedule.cancel_scheduled(session, None, post.id))
        later = datetime.now(timezone.utc) + timedelta(hours=2)
        self.assertEqual(await schedule.send_due_posts(self.Session, self.opener(bot), now=later), 0)
        self.assertEqual(bot.sent, [])

    async def test_a_channel_that_lost_the_bots_rights_fails_the_post(self) -> None:
        channel = await self.channel()
        bot = FakeBot()
        post = await self.schedule(channel, bot)
        async with self.Session() as session:
            await channels.mark_lost(session, shop_id=None, chat_id=CHAT)
        await schedule.send_due_posts(self.Session, self.opener(bot), now=datetime.now(timezone.utc) + timedelta(hours=2))
        self.assertEqual(bot.sent, [])
        async with self.Session() as session:
            row = await session.get(ChannelPost, post.id)
        self.assertEqual((row.status, row.error), (posts.STATUS_FAILED, posts.ERROR_NO_RIGHTS))

    async def test_a_time_in_the_past_is_refused(self) -> None:
        channel = await self.channel()
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await posts.publish_post(session, FakeBot(), shop_id=None, request=posts.PublishRequest(
                    channel.id, "x", send_after=datetime.now(timezone.utc) - timedelta(minutes=5)))


class PendingExpiryTests(_ChannelCase):
    async def test_unapproved_channels_are_dropped_after_a_week_and_left(self) -> None:
        old = datetime.now(timezone.utc) - timedelta(days=8)
        await self.channel(status=channels.STATUS_PENDING, created_at=old, chat_id=-1001)
        await self.channel(status=channels.STATUS_PENDING, chat_id=-1002)
        await self.channel(status=channels.STATUS_ACTIVE, created_at=old, chat_id=-1003)
        left: list[int] = []

        @asynccontextmanager
        async def opener(_session, _shop_id):
            yield SimpleNamespace(leave_chat=AsyncMock(side_effect=lambda chat_id: left.append(chat_id)))

        self.assertEqual(await schedule.expire_pending_channels(self.Session, opener), 1)
        self.assertEqual(left, [-1001])
        async with self.Session() as session:
            remaining = sorted(int(c) for c in await session.scalars(select(ShopChannel.chat_id)))
        self.assertEqual(remaining, [-1003, -1002])


if __name__ == "__main__":
    unittest.main()
