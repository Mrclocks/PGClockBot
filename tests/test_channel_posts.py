"""Channel posts with a tenant's buttons: registry, publishing, buttons on existing posts, automatic buttons,
visits and their tenancy, idempotency and unknown-outcome rules."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendMessage
from sqlalchemy import func, select

from app.db.models import BotUser, ChannelPost, ChannelPostVisit, Order, ShopChannel
from app.services import channel_post_stats as stats
from app.services import channel_posts as posts
from app.services import shop_channels as channels
from app.services.message_buttons import ButtonInput, broadcast_buttons
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users

SHOP = 41
OTHER_SHOP = 42
CHAT = -1001234567890


def _bad_request(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message=text)


class FakeBot:
    """The few Bot calls channel posts make; records sends and edits."""

    def __init__(self, *, username: str = "shop_test_bot", member: object | None = None) -> None:
        self.id = 777
        self.username = username
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.member = member or SimpleNamespace(status="administrator", can_post_messages=True, can_edit_messages=True)
        self.send_error: BaseException | None = None
        self.edit_error: BaseException | None = None
        self.next_message_id = 500

    async def me(self) -> SimpleNamespace:
        return SimpleNamespace(username=self.username)

    async def get_chat_member(self, chat_id: int, user_id: int) -> object:
        return self.member

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> SimpleNamespace:
        if self.send_error is not None:
            raise self.send_error
        self.next_message_id += 1
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=self.next_message_id)

    async def edit_message_reply_markup(self, **kwargs: object) -> bool:
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(kwargs)
        return True


def _keyboard_urls(markup: object) -> list[str]:
    return [button.url for row in markup.inline_keyboard for button in row]


class ChannelPostTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)

    async def _channel(self, *, shop_id: int | None = None, status: str = channels.STATUS_ACTIVE, chat_id: int = CHAT,
                       auto: str | None = None) -> ShopChannel:
        async with self.Session() as session:
            row = ShopChannel(
                shop_key=shop_id or 0, chat_id=chat_id, title="کانال", username="shopchan", status=status,
                can_post=True, can_edit=True, auto_enabled=auto is not None, auto_buttons=auto,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def _buttons(self, *items: ButtonInput, shop_id: int | None = None) -> str | None:
        async with self.Session() as session:
            return await broadcast_buttons(session, list(items), shop_id=shop_id)

    async def test_published_post_carries_link_buttons_that_open_the_bot(self) -> None:
        channel = await self._channel()
        buttons = await self._buttons(ButtonInput("shop"), ButtonInput("wallet", style="success"))
        bot = FakeBot()
        async with self.Session() as session:
            post = await posts.publish_post(
                session, bot, shop_id=None,
                request=posts.PublishRequest(channel.id, "<b>سلام</b>", buttons=buttons, request_key="a" * 32),
            )
        self.assertEqual(post.status, posts.STATUS_SENT)
        self.assertEqual(post.message_id, 501)
        markup = bot.sent[0]["reply_markup"]
        urls = _keyboard_urls(markup)
        self.assertEqual(urls, [f"https://t.me/shop_test_bot?start=go_shop_{post.token}",
                                f"https://t.me/shop_test_bot?start=go_wallet_{post.token}"])
        self.assertTrue(all(b.callback_data is None for row in markup.inline_keyboard for b in row))
        self.assertEqual(markup.inline_keyboard[0][1].style, "success")

    async def test_repeated_publish_request_sends_once(self) -> None:
        channel = await self._channel()
        bot = FakeBot()
        request = posts.PublishRequest(channel.id, "متن", request_key="b" * 32)
        async with self.Session() as session:
            first = await posts.publish_post(session, bot, shop_id=None, request=request)
        async with self.Session() as session:
            second = await posts.publish_post(session, bot, shop_id=None, request=request)
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(bot.sent), 1)

    async def test_unknown_send_outcome_goes_to_review_and_is_not_repeated(self) -> None:
        channel = await self._channel()
        bot = FakeBot()
        bot.send_error = TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="timeout")
        request = posts.PublishRequest(channel.id, "متن", request_key="c" * 32)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await posts.publish_post(session, bot, shop_id=None, request=request)
        bot.send_error = None
        async with self.Session() as session:
            again = await posts.publish_post(session, bot, shop_id=None, request=request)
        self.assertEqual(again.status, posts.STATUS_REVIEW)
        self.assertEqual(bot.sent, [])

    async def test_refused_send_is_failed_with_a_safe_reason(self) -> None:
        channel = await self._channel()
        bot = FakeBot()
        bot.send_error = _bad_request("Bad Request: can't parse entities: secret detail")
        async with self.Session() as session:
            with self.assertRaises(ValueError) as caught:
                await posts.publish_post(session, bot, shop_id=None, request=posts.PublishRequest(channel.id, "متن"))
            row = await session.scalar(select(ChannelPost))
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(row.status, posts.STATUS_FAILED)
        self.assertEqual(row.error, posts.ERROR_REJECTED)

    async def test_another_shop_cannot_publish_to_or_read_a_channel(self) -> None:
        channel = await self._channel(shop_id=SHOP)
        bot = FakeBot()
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await posts.publish_post(session, bot, shop_id=OTHER_SHOP, request=posts.PublishRequest(channel.id, "x"))
            self.assertIsNone(await channels.get_channel(session, OTHER_SHOP, channel.id))
            self.assertIsNone(await channels.get_channel(session, None, channel.id))
            self.assertIsNone(await channels.remove_channel(session, OTHER_SHOP, channel.id))
            self.assertFalse(await channels.set_auto_buttons(session, OTHER_SHOP, channel.id, enabled=False, buttons=None))
        self.assertEqual(bot.sent, [])

    async def test_pending_channel_cannot_be_posted_to(self) -> None:
        channel = await self._channel(status=channels.STATUS_PENDING)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await posts.publish_post(session, FakeBot(), shop_id=None, request=posts.PublishRequest(channel.id, "x"))

    async def test_buttons_under_an_existing_post_are_claimed_once_and_can_be_replaced(self) -> None:
        channel = await self._channel()
        bot = FakeBot()
        first = await self._buttons(ButtonInput("shop"))
        second = await self._buttons(ButtonInput("support"))
        async with self.Session() as session:
            post = await posts.attach_buttons(session, bot, shop_id=None, channel_id=channel.id, message_id=99, buttons=first)
        async with self.Session() as session:
            again = await posts.attach_buttons(session, bot, shop_id=None, channel_id=channel.id, message_id=99, buttons=second)
            count = await session.scalar(select(func.count()).select_from(ChannelPost))
        self.assertEqual(post.id, again.id)
        self.assertEqual(count, 1)
        self.assertEqual(len(bot.edits), 2)
        self.assertIn(f"go_support_{post.token}", _keyboard_urls(bot.edits[1]["reply_markup"])[0])

    async def test_not_modified_edit_counts_as_done_and_removal_clears_buttons(self) -> None:
        channel = await self._channel()
        bot = FakeBot()
        buttons = await self._buttons(ButtonInput("shop"))
        async with self.Session() as session:
            post = await posts.attach_buttons(session, bot, shop_id=None, channel_id=channel.id, message_id=7, buttons=buttons)
        bot.edit_error = _bad_request("Bad Request: message is not modified")
        async with self.Session() as session:
            same = await posts.change_post_buttons(session, bot, shop_id=None, post_id=post.id, buttons=buttons)
        self.assertEqual(same.status, posts.STATUS_SENT)
        bot.edit_error = None
        async with self.Session() as session:
            removed = await posts.change_post_buttons(session, bot, shop_id=None, post_id=post.id, buttons=None)
        self.assertEqual(removed.status, posts.STATUS_REMOVED)
        self.assertIsNone(bot.edits[-1]["reply_markup"])

    async def test_another_shop_cannot_change_a_posts_buttons(self) -> None:
        channel = await self._channel(shop_id=SHOP)
        async with self.Session() as session:
            session.add(ChannelPost(shop_key=SHOP, channel_id=channel.id, kind=posts.KIND_ATTACHED, message_id=5,
                                    token="0123456789", status=posts.STATUS_SENT))
            await session.commit()
            post_id = await session.scalar(select(ChannelPost.id))
        bot = FakeBot()
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await posts.change_post_buttons(session, bot, shop_id=OTHER_SHOP, post_id=post_id, buttons=None)
            self.assertFalse(await stats.forget_post(session, OTHER_SHOP, post_id))
        self.assertEqual(bot.edits, [])

    async def test_hostile_message_ids_are_refused(self) -> None:
        channel = await self._channel()
        buttons = await self._buttons(ButtonInput("shop"))
        for bad in (True, -1, 0, "12a", 2**60, None):
            async with self.Session() as session:
                with self.assertRaises(ValueError):
                    await posts.attach_buttons(
                        session, FakeBot(), shop_id=None, channel_id=channel.id, message_id=bad, buttons=buttons
                    )

    async def test_automatic_buttons_go_under_a_new_post_once(self) -> None:
        auto = await self._buttons(ButtonInput("shop"))
        channel = await self._channel(auto=auto)
        bot = FakeBot()
        message = SimpleNamespace(
            content_type="text", media_group_id=None, reply_markup=None, chat=SimpleNamespace(id=channel.chat_id),
            message_id=31, text="پست تازه", caption=None,
        )
        async with self.Session() as session:
            first = await posts.add_auto_buttons(session, bot, shop_id=None, message=message)
        async with self.Session() as session:
            second = await posts.add_auto_buttons(session, bot, shop_id=None, message=message)
        self.assertIsNotNone(first)
        self.assertEqual(first.kind, posts.KIND_AUTO)
        self.assertIsNone(second)
        self.assertEqual(len(bot.edits), 1)

    async def test_automatic_buttons_skip_albums_posts_with_buttons_and_other_tenants(self) -> None:
        auto = await self._buttons(ButtonInput("shop"))
        channel = await self._channel(auto=auto)
        bot = FakeBot()
        base = dict(content_type="photo", chat=SimpleNamespace(id=channel.chat_id), message_id=40, text=None, caption="")
        async with self.Session() as session:
            album = SimpleNamespace(media_group_id="g1", reply_markup=None, **base)
            self.assertIsNone(await posts.add_auto_buttons(session, bot, shop_id=None, message=album))
            own = SimpleNamespace(media_group_id=None, reply_markup=object(), **base)
            self.assertIsNone(await posts.add_auto_buttons(session, bot, shop_id=None, message=own))
            plain = SimpleNamespace(media_group_id=None, reply_markup=None, **base)
            self.assertIsNone(await posts.add_auto_buttons(session, bot, shop_id=SHOP, message=plain))
        self.assertEqual(bot.edits, [])


class ChannelRegistryTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)

    async def _promote(self, *, by_staff: bool, rights: channels.ChannelRights, shop_id: int | None = SHOP):
        async with self.Session() as session:
            return await channels.record_promotion(
                session, shop_id=shop_id, info=channels.ChannelInfo(CHAT, "کانال من", "mychan"), rights=rights,
                promoted_by=555, by_staff=by_staff,
            )

    async def test_promotion_by_staff_activates_and_by_a_stranger_waits_for_approval(self) -> None:
        full = channels.ChannelRights(True, True, True)
        stranger = await self._promote(by_staff=False, rights=full)
        self.assertEqual(stranger.status, channels.STATUS_PENDING)
        staff = await self._promote(by_staff=True, rights=full)
        self.assertEqual(staff.id, stranger.id)
        self.assertEqual(staff.status, channels.STATUS_ACTIVE)
        # A later promotion by someone else keeps an active channel active.
        again = await self._promote(by_staff=False, rights=channels.ChannelRights(True, True, False))
        self.assertEqual(again.status, channels.STATUS_ACTIVE)
        self.assertFalse(again.can_edit)

    async def test_demotion_marks_the_channel_inactive(self) -> None:
        await self._promote(by_staff=True, rights=channels.ChannelRights(True, True, True))
        self.assertIsNone(await self._promote(by_staff=True, rights=channels.NO_RIGHTS))
        async with self.Session() as session:
            row = await session.scalar(select(ShopChannel))
        self.assertEqual(row.status, channels.STATUS_INACTIVE)
        self.assertFalse(row.can_post)

    async def test_the_same_channel_is_separate_per_tenant(self) -> None:
        full = channels.ChannelRights(True, True, True)
        await self._promote(by_staff=True, rights=full, shop_id=SHOP)
        await self._promote(by_staff=False, rights=full, shop_id=OTHER_SHOP)
        async with self.Session() as session:
            mine = await channels.list_channels(session, SHOP)
            theirs = await channels.list_channels(session, OTHER_SHOP)
        self.assertEqual([c.status for c in mine], [channels.STATUS_ACTIVE])
        self.assertEqual([c.status for c in theirs], [channels.STATUS_PENDING])

    async def test_rights_from_member(self) -> None:
        self.assertEqual(channels.rights_from_member(SimpleNamespace(status="left")), channels.NO_RIGHTS)
        rights = channels.rights_from_member(
            SimpleNamespace(status="administrator", can_post_messages=True, can_edit_messages=None)
        )
        self.assertEqual(rights, channels.ChannelRights(True, True, False))

    async def test_approval_needs_the_bot_to_be_admin(self) -> None:
        row = await self._promote(by_staff=False, rights=channels.ChannelRights(True, True, True))
        async with self.Session() as session:
            channel = await channels.get_channel(session, SHOP, row.id)
            with self.assertRaises(ValueError):
                await channels.apply_rights(session, channel, channels.NO_RIGHTS, approve=True)
            self.assertEqual(channel.status, channels.STATUS_INACTIVE)
            done = await channels.apply_rights(session, channel, channels.ChannelRights(True, True, True), approve=True)
        self.assertEqual(done.status, channels.STATUS_ACTIVE)

    async def test_post_links(self) -> None:
        public = ShopChannel(chat_id=CHAT, username="mychan")
        private = ShopChannel(chat_id=CHAT, username=None)
        self.assertEqual(channels.post_link(public, 12), "https://t.me/mychan/12")
        self.assertEqual(channels.post_link(private, 12), "https://t.me/c/1234567890/12")
        self.assertIsNone(channels.post_link(public, None))


class ChannelVisitTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        sent = datetime.now(timezone.utc) - timedelta(days=1)
        async with self.Session() as session:
            channel = ShopChannel(shop_key=SHOP, chat_id=CHAT, title="c", status=channels.STATUS_ACTIVE)
            session.add(channel)
            await session.flush()
            self.post = ChannelPost(shop_key=SHOP, channel_id=channel.id, kind=posts.KIND_PUBLISHED, message_id=3,
                                    token="abcdef0123", status=posts.STATUS_SENT, sent_at=sent)
            old = BotUser(telegram_id=11, referral_code="v-old", created_at=sent - timedelta(days=3))
            # Made by this very visit (moments ago, after the post went out): a first contact.
            new = BotUser(telegram_id=12, referral_code="v-new", created_at=datetime.now(timezone.utc) - timedelta(minutes=2))
            # Joined after the post, but long before this visit: not brought by the post.
            later = BotUser(telegram_id=13, referral_code="v-later", created_at=sent + timedelta(hours=1))
            await add_rows(session, [self.post, old, new, later])
            await session.commit()
            self.old_id, self.new_id, self.later_id = old.id, new.id, later.id

    async def _person(self, session, person_id: int) -> BotUser:
        return await session.get(BotUser, person_id)

    async def test_visit_is_counted_once_and_new_people_are_marked(self) -> None:
        async with self.Session() as session:
            self.assertTrue(await stats.record_visit(session, shop_id=SHOP, token="abcdef0123",
                                                     person=await self._person(session, self.old_id)))
            self.assertFalse(await stats.record_visit(session, shop_id=SHOP, token="abcdef0123",
                                                      person=await self._person(session, self.old_id)))
            self.assertTrue(await stats.record_visit(session, shop_id=SHOP, token="abcdef0123",
                                                     person=await self._person(session, self.new_id)))
            self.assertTrue(await stats.record_visit(session, shop_id=SHOP, token="abcdef0123",
                                                     person=await self._person(session, self.later_id)))
            counts = await stats.post_stats(session, SHOP, [self.post.id])
        self.assertEqual(counts[self.post.id], stats.PostStats(visitors=3, new_people=1, buyers=0, orders=0))

    async def test_a_token_opened_in_another_shops_bot_is_not_counted(self) -> None:
        async with self.Session() as session:
            person = await self._person(session, self.old_id)
            self.assertFalse(await stats.record_visit(session, shop_id=OTHER_SHOP, token="abcdef0123", person=person))
            self.assertFalse(await stats.record_visit(session, shop_id=None, token="abcdef0123", person=person))
            self.assertFalse(await stats.record_visit(session, shop_id=SHOP, token="'; drop", person=person))
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChannelPostVisit)), 0)
            self.assertEqual(await stats.post_stats(session, OTHER_SHOP, [self.post.id]), {})

    async def test_purchases_after_the_visit_in_the_same_shop_are_counted(self) -> None:
        async with self.Session() as session:
            await stats.record_visit(session, shop_id=SHOP, token="abcdef0123", person=await self._person(session, self.old_id))
            later = datetime.now(timezone.utc) + timedelta(minutes=5)
            session.add_all([
                Order(user_id=self.old_id, reseller_id=SHOP, amount=100, status="delivered", delivered_at=later),
                Order(user_id=self.old_id, reseller_id=OTHER_SHOP, amount=100, status="delivered", delivered_at=later),
                Order(user_id=self.old_id, reseller_id=SHOP, amount=100, status="pending"),
            ])
            await session.commit()
            counts = await stats.post_stats(session, SHOP, [self.post.id])
        self.assertEqual(counts[self.post.id].buyers, 1)
        self.assertEqual(counts[self.post.id].orders, 1)


if __name__ == "__main__":
    unittest.main()
