"""Channel post tools: publishing options, the forwarded post's buttons message, editing, removal (now and timed),
pinning, drafts, plan buttons in the bot's picker, the premium emoji check of the preview, previews sent with
exactly their own buttons (no automatic «🏠 منوی اصلی»), and the migration.

Every mutation is checked for another shop, repeated calls and Telegram refusing or not answering."""

from __future__ import annotations

import importlib.util
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import sqlalchemy as sa
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, MessageEntity
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.bot.broadcast_media_input import answer_preview
from app.bot.channel_post_confirm import (
    BOT_PREMIUM_OK,
    FORWARD_OFF,
    PREMIUM_EXPLAINED,
    _bot_preview,
    confirm_markup,
    confirm_text,
    options_from_state,
)
from app.bot.dead_end_guard import Answers, note_request
from app.bot.handlers.channel_hub import CB_CARD, post_action_rows
from app.bot.handlers.channel_publish_options import next_preview
from app.bot.panel_history import panel_history
from app.db.models import BotUser, ChannelPost, ChannelPostDraft, Plan, ShopChannel
from app.services import channel_drafts as drafts
from app.services import channel_post_actions as actions
from app.services import channel_post_schedule as schedule
from app.services import channel_posts as posts
from app.services import shop_channels as channels
from app.services.main_menu_button import suppress_main_menu
from app.services.message_buttons import ButtonInput, broadcast_buttons, plan_button_label
from app.services.notifications import _send_to_chats
from tests.chat_sim import ChatSim
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine
from tests.test_channel_forward import ForwardingBot
from tests.test_channel_posts import CHAT, FakeBot

SHOP = 41
OTHER_SHOP = 42
NOW = datetime.now(timezone.utc)


def _bad_request(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message=text)


class ToolsBot(ForwardingBot):
    """A fake bot that also edits text, deletes and pins, recording each call; each can be made to fail."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.text_edits: list[dict] = []
        self.deletes: list[dict] = []
        self.pins: list[tuple[str, int]] = []
        self.text_error: BaseException | None = None
        self.delete_error: BaseException | None = None

    async def edit_message_text(self, **kwargs: object) -> bool:
        if self.text_error is not None:
            raise self.text_error
        self.text_edits.append(kwargs)
        return True

    async def edit_message_caption(self, **kwargs: object) -> bool:
        if self.text_error is not None:
            raise self.text_error
        self.text_edits.append({"caption_edit": True, **kwargs})
        return True

    async def delete_messages(self, **kwargs: object) -> bool:
        if self.delete_error is not None:
            raise self.delete_error
        self.deletes.append(kwargs)
        return True

    async def pin_chat_message(self, **kwargs: object) -> bool:
        self.pins.append(("pin", int(kwargs["message_id"])))
        return True

    async def unpin_chat_message(self, **kwargs: object) -> bool:
        self.pins.append(("unpin", int(kwargs["message_id"])))
        return True


class _Base(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            row = ShopChannel(shop_key=SHOP, chat_id=CHAT, title="کانال", username="shopchan",
                              status=channels.STATUS_ACTIVE, can_post=True, can_edit=True)
            session.add(row)
            await session.commit()
            self.channel_id = row.id
            self.buttons = await broadcast_buttons(session, [ButtonInput("shop")], shop_id=SHOP)

    async def publish(self, bot: FakeBot, **extra: object) -> ChannelPost:
        async with self.Session() as session:
            return await posts.publish_post(session, bot, shop_id=SHOP, request=posts.PublishRequest(
                self.channel_id, extra.pop("text", "سلام https://example.com"), buttons=self.buttons, **extra,
            ))

    async def row(self, post_id: int) -> ChannelPost:
        async with self.Session() as session:
            return await session.get(ChannelPost, post_id)


class PublishOptionTests(_Base):
    async def test_options_reach_telegram_now_and_when_a_scheduled_post_is_due(self) -> None:
        options = posts.PostOptions(silent=True, protect=True, link_preview=posts.PREVIEW_OFF)
        bot = ToolsBot()
        await self.publish(bot, options=options)
        later = await self.publish(bot, options=options, send_after=NOW + timedelta(hours=1))
        self.assertEqual(later.status, posts.STATUS_SCHEDULED)

        @asynccontextmanager
        async def opener(_session, _shop_id):
            yield bot

        await schedule.send_due_posts(self.Session, opener, now=NOW + timedelta(hours=2))
        self.assertEqual(len(bot.sent), 2)
        for sent in bot.sent:
            self.assertTrue(sent["disable_notification"])
            self.assertTrue(sent["protect_content"])
            self.assertTrue(sent["link_preview_options"].is_disabled)

    async def test_default_options_notify_and_keep_the_preview(self) -> None:
        bot = ToolsBot()
        await self.publish(bot)
        self.assertFalse(bot.sent[0]["disable_notification"])
        self.assertNotIn("link_preview_options", bot.sent[0])

    def test_an_unknown_link_preview_is_refused_and_unreadable_state_falls_back(self) -> None:
        with self.assertRaises(ValueError):
            posts.PostOptions(link_preview="<b>")
        self.assertEqual(options_from_state({"chn_silent": "yes", "chn_preview": "<b>"}), posts.PostOptions())
        self.assertEqual([next_preview(p) for p in posts.LINK_PREVIEWS], ["off", "above", "show"])


class ForwardCaptionTests(_Base):
    async def test_the_buttons_message_uses_the_channel_text_escaped_and_never_notifies(self) -> None:
        async with self.Session() as session:
            await channels.set_buttons_caption(session, SHOP, self.channel_id, "<b>خرید</b> 👇")
        bot = ToolsBot(edit_refused=True)
        await self.publish(bot, forward_from=(7001, 55), options=posts.PostOptions(silent=False))
        companion = bot.sent[0]
        self.assertEqual(companion["text"], "&lt;b&gt;خرید&lt;/b&gt; 👇")
        self.assertTrue(companion["disable_notification"])

    async def test_the_default_text_is_words_not_a_lone_emoji(self) -> None:
        bot = ToolsBot(edit_refused=True)
        await self.publish(bot, forward_from=(7001, 55))
        self.assertEqual(bot.sent[0]["text"], posts.FORWARD_BUTTONS_TEXT)
        self.assertGreater(len(posts.FORWARD_BUTTONS_TEXT.split()), 1)

    async def test_caption_is_validated_and_scoped_to_the_shop(self) -> None:
        async with self.Session() as session:
            for bad in ("", "   ", "x" * 65):
                with self.assertRaises(ValueError):
                    await channels.set_buttons_caption(session, SHOP, self.channel_id, bad)
            self.assertFalse(await channels.set_buttons_caption(session, OTHER_SHOP, self.channel_id, "سلام"))
            self.assertTrue(await channels.set_buttons_caption(session, SHOP, self.channel_id, "a\u202eb"))
            row = await session.get(ShopChannel, self.channel_id, populate_existing=True)
        self.assertEqual(row.buttons_caption, "ab")


class EditTextTests(_Base):
    async def test_new_text_replaces_the_post_and_keeps_its_buttons(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        async with self.Session() as session:
            edited = await actions.edit_post_text(session, bot, shop_id=SHOP, post_id=post.id, text="<b>تازه</b>")
        self.assertEqual(edited.text, "<b>تازه</b>")
        call = bot.text_edits[0]
        self.assertEqual((call["chat_id"], call["message_id"]), (CHAT, post.message_id))
        self.assertIn(f"start=go_shop_{post.token}", call["reply_markup"].inline_keyboard[0][0].url)

    async def test_not_modified_counts_as_done_and_a_refusal_changes_nothing(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        bot.text_error = _bad_request("Bad Request: message is not modified")
        async with self.Session() as session:
            await actions.edit_post_text(session, bot, shop_id=SHOP, post_id=post.id, text="همان")
        bot.text_error = _bad_request("Bad Request: message can't be edited")
        async with self.Session() as session:
            with self.assertRaises(ValueError) as caught:
                await actions.edit_post_text(session, bot, shop_id=SHOP, post_id=post.id, text="دیگر")
        self.assertEqual(str(caught.exception), actions.EDIT_REFUSED)
        self.assertEqual((await self.row(post.id)).text, "همان")

    async def test_forwarded_attached_and_other_shops_posts_cannot_be_edited(self) -> None:
        bot = ToolsBot()
        forwarded = await self.publish(bot, forward_from=(7001, 55))
        async with self.Session() as session:
            attached = await posts.attach_buttons(
                session, bot, shop_id=SHOP, channel_id=self.channel_id, message_id=9, buttons=self.buttons
            )
        own = await self.publish(bot)
        cases = [(SHOP, forwarded.id, actions.FORWARDED), (SHOP, attached.id, actions.NOT_OWN),
                 (OTHER_SHOP, own.id, posts.NOT_FOUND)]
        for shop, post_id, reason in cases:
            async with self.Session() as session:
                with self.assertRaises(ValueError) as caught:
                    await actions.edit_post_text(session, bot, shop_id=shop, post_id=post_id, text="x")
            self.assertEqual(str(caught.exception), reason)
        self.assertEqual(bot.text_edits, [])


class RemovalTests(_Base):
    async def test_a_post_and_its_buttons_message_are_removed_once(self) -> None:
        bot = ToolsBot(edit_refused=True)
        post = await self.publish(bot, forward_from=(7001, 55))
        async with self.Session() as session:
            removed = await actions.delete_post(session, bot, shop_id=SHOP, post_id=post.id)
        self.assertEqual(removed.status, posts.STATUS_DELETED)
        self.assertEqual(bot.deletes, [{"chat_id": CHAT, "message_ids": [501, 502], "request_timeout": 20}])
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await actions.delete_post(session, bot, shop_id=SHOP, post_id=post.id)
        self.assertEqual(len(bot.deletes), 1)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await posts.change_post_buttons(session, bot, shop_id=SHOP, post_id=post.id, buttons=None)
        self.assertEqual(bot.edits, [], "a removed post's buttons are not edited")

    async def test_a_refused_removal_puts_the_post_back_and_a_gone_message_counts_as_removed(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        bot.delete_error = _bad_request("Bad Request: message can't be deleted")
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await actions.delete_post(session, bot, shop_id=SHOP, post_id=post.id)
        self.assertEqual((await self.row(post.id)).status, posts.STATUS_SENT)
        bot.delete_error = _bad_request("Bad Request: message to delete not found")
        async with self.Session() as session:
            await actions.delete_post(session, bot, shop_id=SHOP, post_id=post.id)
        self.assertEqual((await self.row(post.id)).status, posts.STATUS_DELETED)

    async def test_another_shop_cannot_remove_or_time_a_post(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await actions.delete_post(session, bot, shop_id=OTHER_SHOP, post_id=post.id)
            with self.assertRaises(ValueError):
                await actions.set_delete_after(session, shop_id=OTHER_SHOP, post_id=post.id, moment=NOW + timedelta(hours=1))
        self.assertEqual(bot.deletes, [])
        self.assertIsNone((await self.row(post.id)).delete_after)


class TimedRemovalTests(_Base):
    def opener(self, bot: FakeBot | None):
        @asynccontextmanager
        async def open_bot(_session, _shop_id):
            yield bot

        return open_bot

    async def test_the_time_must_be_after_publishing_and_within_thirty_days(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        later = await self.publish(bot, send_after=NOW + timedelta(hours=5))
        bad = [(post.id, NOW - timedelta(minutes=1)), (post.id, NOW + timedelta(days=31)),
               (later.id, NOW + timedelta(hours=2)), (post.id, datetime(2030, 1, 1))]
        async with self.Session() as session:
            for post_id, moment in bad:
                with self.assertRaises(ValueError):
                    await actions.set_delete_after(session, shop_id=SHOP, post_id=post_id, moment=moment)
            await actions.set_delete_after(session, shop_id=SHOP, post_id=later.id, moment=NOW + timedelta(hours=6))

    async def test_a_due_post_is_removed_once_even_when_the_job_runs_twice(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        async with self.Session() as session:
            await actions.set_delete_after(session, shop_id=SHOP, post_id=post.id, moment=NOW + timedelta(hours=1))
        self.assertEqual(await actions.remove_due_posts(self.Session, self.opener(bot), now=NOW), 0)
        due = NOW + timedelta(hours=2)
        self.assertEqual(await actions.remove_due_posts(self.Session, self.opener(bot), now=due), 1)
        self.assertEqual(await actions.remove_due_posts(self.Session, self.opener(bot), now=due), 0)
        self.assertEqual(len(bot.deletes), 1)
        row = await self.row(post.id)
        self.assertEqual((row.status, row.delete_after), (posts.STATUS_DELETED, None))

    async def test_a_cancelled_timer_removes_nothing(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        async with self.Session() as session:
            await actions.set_delete_after(session, shop_id=SHOP, post_id=post.id, moment=NOW + timedelta(hours=1))
            await actions.set_delete_after(session, shop_id=SHOP, post_id=post.id, moment=None)
        self.assertEqual(await actions.remove_due_posts(self.Session, self.opener(bot), now=NOW + timedelta(hours=2)), 0)
        self.assertEqual(bot.deletes, [])

    async def test_a_refused_or_unanswered_timed_removal_is_recorded_and_not_retried(self) -> None:
        bot = ToolsBot()
        for error in (_bad_request("Bad Request: message can't be deleted"),
                      TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="timeout")):
            bot.delete_error = None
            post = await self.publish(bot)
            async with self.Session() as session:
                await actions.set_delete_after(session, shop_id=SHOP, post_id=post.id, moment=NOW + timedelta(hours=1))
            bot.delete_error = error
            due = NOW + timedelta(hours=2)
            self.assertEqual(await actions.remove_due_posts(self.Session, self.opener(bot), now=due), 0)
            row = await self.row(post.id)
            self.assertEqual((row.status, row.error, row.delete_after), (posts.STATUS_SENT, posts.ERROR_DELETE_REFUSED, None))
            self.assertEqual(await actions.remove_due_posts(self.Session, self.opener(bot), now=due), 0)

    async def test_a_tenant_without_a_bot_records_the_failure(self) -> None:
        post = await self.publish(ToolsBot())
        async with self.Session() as session:
            await actions.set_delete_after(session, shop_id=SHOP, post_id=post.id, moment=NOW + timedelta(hours=1))
        await actions.remove_due_posts(self.Session, self.opener(None), now=NOW + timedelta(hours=2))
        row = await self.row(post.id)
        self.assertEqual((row.status, row.error), (posts.STATUS_SENT, posts.ERROR_DELETE_REFUSED))


class PinTests(_Base):
    async def test_pin_and_unpin_are_recorded_and_scoped_to_the_shop(self) -> None:
        bot = ToolsBot()
        post = await self.publish(bot)
        async with self.Session() as session:
            pinned = await actions.set_pinned(session, bot, shop_id=SHOP, post_id=post.id, pinned=True)
            self.assertTrue(pinned.pinned)
            with self.assertRaises(ValueError):
                await actions.set_pinned(session, bot, shop_id=OTHER_SHOP, post_id=post.id, pinned=False)
            unpinned = await actions.set_pinned(session, bot, shop_id=SHOP, post_id=post.id, pinned=False)
        self.assertFalse(unpinned.pinned)
        self.assertEqual(bot.pins, [("pin", post.message_id), ("unpin", post.message_id)])


class PostCardTests(unittest.TestCase):
    def labels(self, **values: object) -> list[str]:
        post = SimpleNamespace(**{
            "id": 5, "kind": posts.KIND_PUBLISHED, "message_id": 10, "status": posts.STATUS_SENT, "buttons": "[]",
            "source_message_id": None, "pinned": False, **values,
        })
        return [b.text for row in post_action_rows(post, {}) for b in row]

    def test_the_bots_own_post_offers_every_action(self) -> None:
        shown = " ".join(self.labels())
        for label in ("ویرایش متن", "سنجاق", "حذف خودکار", "حذف از کانال"):
            self.assertIn(label, shown)

    def test_a_forward_has_no_text_edit_and_another_post_cannot_be_removed(self) -> None:
        self.assertNotIn("ویرایش متن", " ".join(self.labels(source_message_id=3)))
        attached = " ".join(self.labels(kind=posts.KIND_ATTACHED))
        self.assertNotIn("حذف از کانال", attached)
        self.assertIn("سنجاق", attached)

    def test_a_removed_post_offers_nothing(self) -> None:
        self.assertEqual(self.labels(status=posts.STATUS_DELETED), [])


class DraftServiceTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)

    async def test_drafts_are_kept_per_shop_and_bounded(self) -> None:
        async with self.Session() as session:
            mine = await drafts.save_draft(session, SHOP, drafts.DraftContent(text="<b>تخفیف</b>   ویژه"))
            self.assertEqual(mine.title, "تخفیف ویژه")
            self.assertIsNone(await drafts.get_draft(session, OTHER_SHOP, mine.id))
            self.assertEqual(await drafts.list_drafts(session, OTHER_SHOP), [])
            self.assertFalse(await drafts.delete_draft(session, OTHER_SHOP, mine.id))
            for number in range(drafts.DRAFTS_PER_SHOP - 1):
                await drafts.save_draft(session, SHOP, drafts.DraftContent(text=f"پست {number}"))
            with self.assertRaises(ValueError):
                await drafts.save_draft(session, SHOP, drafts.DraftContent(text="یکی بیشتر"))
            self.assertTrue(await drafts.delete_draft(session, SHOP, mine.id))

    async def test_empty_drafts_and_unknown_media_are_refused(self) -> None:
        async with self.Session() as session:
            for content in (drafts.DraftContent(text="  "), drafts.DraftContent(text="x", media_kind="doc", media_file_id="f")):
                with self.assertRaises(ValueError):
                    await drafts.save_draft(session, SHOP, content)
            photo = await drafts.save_draft(session, SHOP, drafts.DraftContent(text="", media_kind="photo", media_file_id="f"))
        self.assertEqual(photo.title, "🖼 عکس")


class ConfirmScreenTests(unittest.IsolatedAsyncioTestCase):
    channel = SimpleNamespace(title="<کانال>", id=3)

    def buttons(self, data: dict) -> list[str]:
        return [b.text for row in confirm_markup({}, 3, data).inline_keyboard for b in row]

    def test_a_premium_text_explains_both_ways_and_offers_the_switch_off(self) -> None:
        data = {"chn_premium": True, "chn_source": [1, 2]}
        self.assertIn(PREMIUM_EXPLAINED, confirm_text(self.channel, data))
        self.assertIn("&lt;کانال&gt;", confirm_text(self.channel, data))
        self.assertIn(FORWARD_OFF, self.buttons(data))

    def test_a_bot_that_keeps_premium_emoji_is_never_offered_the_forward(self) -> None:
        data = {"chn_premium": True, "chn_source": [1, 2], "chn_bot_premium": True, "chn_forward": True}
        self.assertIn(BOT_PREMIUM_OK, confirm_text(self.channel, data))
        self.assertFalse([b for b in self.buttons(data) if "فوروارد" in b])

    def test_a_plain_text_has_no_switch(self) -> None:
        self.assertFalse([b for b in self.buttons({"chn_source": [1, 2]}) if "فوروارد" in b])

    async def test_the_preview_tells_whether_the_bot_kept_the_premium_emoji(self) -> None:
        emoji = MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="1")

        def chat(entities: list[MessageEntity] | None):
            async def answer(*_args: object, **_kwargs: object) -> Message:
                return Message(message_id=1, date=NOW, chat=Chat(id=1, type="private"), text="🔥", entities=entities)

            return SimpleNamespace(answer=answer)

        data = {"chn_text": '<tg-emoji emoji-id="1">🔥</tg-emoji>'}
        self.assertTrue(await _bot_preview(chat([emoji]), data, None))
        self.assertFalse(await _bot_preview(chat(None), data, None))


class _BotFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6201)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=1, telegram_id=6201, referral_code="own", role="admin"))
            channel = ShopChannel(shop_key=0, chat_id=CHAT, title="کانال", status=channels.STATUS_ACTIVE,
                                  can_post=True, can_edit=True)
            session.add_all([channel, Plan(id=7, name="پلن طلایی", price=10)])
            await session.commit()
            self.channel_id = channel.id

    async def open_card(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data=f"{CB_CARD}{self.channel_id}")]])
        await _send_to_chats(self.sim.bot, [self.sim.telegram_id], "📣", markup=markup)
        await self.sim.tap("x")

    def channel_sends(self) -> list[SendMessage]:
        return [m for m in self.sim.telegram.requests if isinstance(m, SendMessage) and m.chat_id == CHAT]


class PlanPickerFlowTests(_BotFlow):
    async def test_a_plan_chosen_in_the_bot_becomes_a_checkout_link_under_the_post(self) -> None:
        await self.open_card()
        await self.sim.tap("پست جدید")
        await self.sim.type("پلن جدید رسید")
        await self.sim.tap("بله، دکمه بگذار")
        await self.sim.tap("پلن مشخص")
        await self.sim.tap("پلن طلایی")
        await self.sim.tap("ادامه (1)")
        await self.sim.tap("✅ ادامه")
        await self.sim.tap("انتشار در کانال")
        button = self.channel_sends()[0].reply_markup.inline_keyboard[0][0]
        self.assertEqual(button.text, plan_button_label("پلن طلایی"))
        self.assertTrue(button.url.startswith("https://t.me/pgclock_test_bot?start=go_p7_"))

    async def test_a_plan_id_this_shop_does_not_sell_is_refused(self) -> None:
        await self.open_card()
        await self.sim.tap("پست جدید")
        await self.sim.type("متن")
        await self.sim.tap("بله، دکمه بگذار")
        checklist = next(m for m in reversed(self.sim.telegram.visible()) if m.inline)
        await self.sim._tap(checklist, "mbp:pk:999")
        self.assertTrue(self.sim.telegram.alerts)


class DraftAndOptionsFlowTests(_BotFlow):
    async def test_a_saved_draft_is_published_from_the_card_with_the_chosen_options(self) -> None:
        await self.open_card()
        await self.sim.tap("پست جدید")
        await self.sim.type("پیشنهاد آخر هفته")
        await self.sim.tap("ارسال بدون دکمه")
        await self.sim.tap("ذخیره به‌عنوان پیش‌نویس")
        async with self.sim.Session() as session:
            self.assertEqual(len(list(await session.scalars(select(ChannelPostDraft)))), 1)
        await self.open_card()
        await self.sim.tap("پیش‌نویس‌ها")
        await self.sim.tap("پیشنهاد آخر هفته")
        await self.sim.tap("انتشار در این کانال")
        await self.sim.tap("گزینه‌های انتشار")
        await self.sim.tap("بی‌صدا")
        await self.sim.tap("بازگشت")
        await self.sim.tap("انتشار در کانال")
        sends = self.channel_sends()
        self.assertEqual([m.text for m in sends], ["پیشنهاد آخر هفته"])
        self.assertTrue(sends[0].disable_notification)
        async with self.sim.Session() as session:
            post = await session.scalar(select(ChannelPost))
        self.assertTrue(post.silent)


class ExactPreviewTests(_BotFlow):
    def preview(self, text: str) -> SendMessage:
        return next(m for m in self.sim.telegram.requests if isinstance(m, SendMessage) and m.text == text)

    async def test_a_post_without_buttons_is_previewed_without_a_home_button(self) -> None:
        await self.open_card()
        await self.sim.tap("پست جدید")
        await self.sim.type("پست بدون دکمه")
        await self.sim.tap("ارسال بدون دکمه")
        self.assertIsNone(self.preview("پست بدون دکمه").reply_markup)
        shown = next(m for m in self.sim.telegram.visible() if m.text == "پست بدون دکمه" and m.from_bot)
        self.assertEqual(shown.inline, [])

    async def test_a_broadcast_preview_carries_only_its_own_buttons(self) -> None:
        chat = Message(message_id=1, date=NOW, chat=Chat(id=self.sim.telegram_id, type="private")).as_(self.sim.bot)
        await self.sim.bot.send_message(self.sim.telegram_id, "پیام عادی")
        self.assertIsNotNone(self.preview("پیام عادی").reply_markup, "an ordinary message gets the home row")
        await answer_preview(chat, "پیش‌نمایش گروهی", None)
        self.assertIsNone(self.preview("پیش‌نمایش گروهی").reply_markup)
        own = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="خرید", url="https://t.me/x")]])
        await answer_preview(chat, "با دکمه", None, markup=own)
        self.assertEqual(self.preview("با دکمه").reply_markup, own)


class DeadEndGuardTests(unittest.TestCase):
    def test_a_message_sent_with_exact_markup_is_not_a_dead_end(self) -> None:
        method = SendMessage(chat_id=5, text="پیش‌نمایش")
        sent = Message(message_id=9, date=NOW, chat=Chat(id=5, type="private"), text="پیش‌نمایش")
        answers = Answers(bot_id=1, chat_id=5)
        with suppress_main_menu():
            note_request(answers, 1, method, sent)
        self.assertIsNone(answers.bare_id)
        note_request(answers, 1, method, sent)
        self.assertEqual(answers.bare_id, 9)


class ChannelPostToolsMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0180_channel_post_tools.py"
        spec = importlib.util.spec_from_file_location("m0180", path)
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        added = {"silent", "protect_content", "link_preview", "delete_after", "pinned"}
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE channel_posts (id INTEGER PRIMARY KEY, token TEXT)"))
            conn.execute(sa.text("CREATE TABLE shop_channels (id INTEGER PRIMARY KEY, title TEXT)"))
            conn.execute(sa.text("INSERT INTO channel_posts (id, token) VALUES (1, 'tok')"))
            conn.execute(sa.text("INSERT INTO shop_channels (id, title) VALUES (1, 'c')"))
            for down in (False, False, True):
                with Operations.context(MigrationContext.configure(conn)):
                    (migration.downgrade if down else migration.upgrade)()
                inspector = sa.inspect(conn)
                columns = {c["name"] for c in inspector.get_columns("channel_posts")}
                if not down:
                    self.assertTrue(added <= columns)
                    self.assertIn("buttons_caption", {c["name"] for c in inspector.get_columns("shop_channels")})
                    self.assertTrue(inspector.has_table("channel_post_drafts"))
                    row = conn.execute(sa.text("SELECT silent, link_preview FROM channel_posts")).one()
                    self.assertEqual(tuple(row), (False, "show"))
            self.assertFalse(added & columns)
            self.assertFalse(sa.inspect(conn).has_table("channel_post_drafts"))
            self.assertEqual(conn.execute(sa.text("SELECT token FROM channel_posts")).scalar(), "tok")
            self.assertEqual(conn.execute(sa.text("SELECT title FROM shop_channels")).scalar(), "c")


if __name__ == "__main__":
    unittest.main()
