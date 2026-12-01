"""Channels in the bot: a shared start link opens its screen and counts the visit, the staff screens stay within
the bot's tenant, a promotion records the channel, the channel picker keyboard may reach the chat, and a notice
button never opens a screen outside a private chat."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import MessageEntity
from aiogram.types import Chat, ChatMemberAdministrator, ChatMemberLeft, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, User
from sqlalchemy import func, select

from app.bot.chat_screen import keyboard_plan
from app.bot.handlers import channel_events
from app.bot.handlers.channel_hub import CB_ADD, CB_CARD, CB_HUB, hub_markup, is_pick_cancel, pick_keyboard
from app.bot.handlers.notice_panels import open_notice_screen
from app.bot.panel_history import panel_history
from app.db.models import BotUser, ChannelPost, ChannelPostVisit, ShopChannel
from app.services import shop_channels as channels
from app.services.notifications import _send_to_chats
from app.services.rich_text import pack_rich_text
from tests.chat_sim import ChatSim
from tests.postgres_support import PostgresTestCase

CHAT = -1009876543210


class _Flow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def show(self, label: str, data: str) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=data)]])
        await _send_to_chats(self.sim.bot, [self.sim.telegram_id], "📢", markup=markup)

    def visible_text(self) -> str:
        return "\n".join(m.text for m in self.sim.telegram.visible())


class SharedStartLinkTests(_Flow):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sim = ChatSim(6101, name="Customer")
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        sent = datetime.now(timezone.utc) - timedelta(hours=1)
        async with self.sim.Session() as session:
            channel = ShopChannel(shop_key=0, chat_id=CHAT, title="c", status=channels.STATUS_ACTIVE)
            session.add(channel)
            await session.flush()
            session.add(ChannelPost(shop_key=0, channel_id=channel.id, kind="published", message_id=1,
                                    token="abcabcabc1", status="sent", sent_at=sent))
            session.add(ChannelPost(shop_key=55, channel_id=channel.id, kind="published", message_id=2,
                                    token="abcabcabc2", status="sent", sent_at=sent))
            await session.commit()

    async def test_a_shared_link_opens_its_screen_and_counts_the_visit_once(self) -> None:
        await self.sim.type("/start go_support_abcabcabc1")
        await self.sim.type("/start go_support_abcabcabc1")
        texts = self.visible_text()
        self.assertNotIn("در دسترس نیست", texts)
        self.assertNotIn("⏳", texts)
        async with self.sim.Session() as session:
            visits = list(await session.scalars(select(ChannelPostVisit)))
        self.assertEqual(len(visits), 1)
        self.assertTrue(visits[0].is_new)

    async def test_another_tenants_post_token_is_not_counted_here(self) -> None:
        await self.sim.type("/start go_support_abcabcabc2")
        async with self.sim.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ChannelPostVisit)), 0)

    async def test_a_plan_that_is_not_sold_here_is_not_opened(self) -> None:
        await self.sim.type("/start go_p999")
        self.assertIn("دیگر فروخته نمی‌شود", self.visible_text())

    async def test_a_hostile_payload_falls_back_to_the_home(self) -> None:
        await self.sim.type("/start go_adm:dash")
        self.assertNotIn("⏳", self.visible_text())
        self.assertFalse(self.sim.telegram.alerts)


class StaffChannelScreenTests(_Flow):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sim = ChatSim(6102)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=1, telegram_id=6102, referral_code="own", role="admin"))
            mine = ShopChannel(shop_key=0, chat_id=CHAT, title="کانال پلتفرم", status=channels.STATUS_ACTIVE,
                               can_post=True, can_edit=True)
            theirs = ShopChannel(shop_key=77, chat_id=CHAT, title="کانال فروشگاه", status=channels.STATUS_ACTIVE)
            session.add_all([mine, theirs])
            await session.commit()
            self.mine, self.theirs = mine.id, theirs.id

    async def test_the_hub_lists_only_this_bots_channels(self) -> None:
        await self.show("📣 کانال‌ها", CB_HUB)
        await self.sim.tap("📣 کانال‌ها")
        shown = [text for m in self.sim.telegram.visible() for text in m.buttons()]
        self.assertTrue(any("کانال پلتفرم" in t for t in shown))
        self.assertFalse(any("کانال فروشگاه" in t for t in shown))
        self.assertTrue(any("افزودن کانال" in t for t in shown))

    async def test_another_tenants_channel_card_is_refused(self) -> None:
        await self.show("x", f"{CB_CARD}{self.theirs}")
        await self.sim.tap("x")
        self.assertTrue(self.sim.telegram.alerts)

    async def test_the_card_offers_posting_and_buttons(self) -> None:
        await self.show("x", f"{CB_CARD}{self.mine}")
        await self.sim.tap("x")
        shown = [text for m in self.sim.telegram.visible() for text in m.buttons()]
        for label in ("پست جدید", "دکمه روی پست موجود", "دکمهٔ خودکار"):
            self.assertTrue(any(label in t for t in shown), label)

    async def test_a_new_post_is_previewed_then_published_with_link_buttons(self) -> None:
        await self.show("x", f"{CB_CARD}{self.mine}")
        await self.sim.tap("x")
        await self.sim.tap("پست جدید")
        await self.sim.type("سلام کانال")
        await self.sim.tap("بله، دکمه بگذار")
        await self.sim.tap("پشتیبانی")
        await self.sim.tap("ادامه (1)")
        await self.sim.tap("✅ ادامه")
        sends = [m for m in self.sim.telegram.requests if type(m).__name__ == "SendMessage" and m.text == "سلام کانال"]
        self.assertEqual(len(sends), 1, "the preview")
        self.assertEqual(sends[0].chat_id, self.sim.telegram_id)
        await self.sim.tap("انتشار در کانال")
        to_channel = [m for m in self.sim.telegram.requests if type(m).__name__ == "SendMessage" and m.chat_id == CHAT]
        self.assertEqual(len(to_channel), 1)
        button = to_channel[0].reply_markup.inline_keyboard[0][0]
        self.assertIsNone(button.callback_data)
        self.assertTrue(button.url.startswith("https://t.me/pgclock_test_bot?start=go_support_"))
        async with self.sim.Session() as session:
            post = await session.scalar(select(ChannelPost))
        self.assertEqual(post.status, "sent")
        self.assertIn(post.token, button.url)


class StaffWithoutAccessTests(_Flow):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sim = ChatSim(6103, name="Customer")
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)

    async def test_a_customer_cannot_open_the_channel_screens(self) -> None:
        await self.show("x", CB_HUB)
        await self.sim.tap("x")
        self.assertTrue(self.sim.telegram.alerts)
        self.assertNotIn("افزودن کانال", self.visible_text())


def _membership(*, admin: bool, promoter: int) -> ChatMemberUpdated:
    bot_user = User(id=777, is_bot=True, first_name="bot")
    new = (
        ChatMemberAdministrator(
            user=bot_user, can_be_edited=False, is_anonymous=False, can_manage_chat=True, can_delete_messages=False,
            can_manage_video_chats=False, can_restrict_members=False, can_promote_members=False, can_change_info=False,
            can_invite_users=False, can_post_stories=False, can_edit_stories=False, can_delete_stories=False,
            can_send_welcome_messages=False,
            can_post_messages=True, can_edit_messages=True,
        )
        if admin
        else ChatMemberLeft(user=bot_user)
    )
    return ChatMemberUpdated(
        chat=Chat(id=CHAT, type="channel", title="کانال"), from_user=User(id=promoter, is_bot=False, first_name="p"),
        date=datetime.now(timezone.utc), old_chat_member=ChatMemberLeft(user=bot_user), new_chat_member=new,
    )


class PromotionHandlerTests(PostgresTestCase):
    async def _run(self, event: ChatMemberUpdated, *, staff_of: int | None | str) -> None:
        tenant = None if staff_of == "none" else SimpleNamespace(shop_id=staff_of)
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(channel_events, "tenant_of_telegram_user", AsyncMock(return_value=tenant)):
            async with self.Session() as session:
                await channel_events.on_bot_membership(event, bot, session)
        self.bot = bot

    async def test_promotion_by_the_owner_activates_and_tells_them(self) -> None:
        await self._run(_membership(admin=True, promoter=11), staff_of=None)
        async with self.Session() as session:
            row = await session.scalar(select(ShopChannel))
        self.assertEqual((row.shop_key, row.status, row.can_edit), (0, channels.STATUS_ACTIVE, True))
        self.bot.send_message.assert_awaited_once()

    async def test_promotion_by_a_stranger_waits_and_nobody_is_messaged(self) -> None:
        await self._run(_membership(admin=True, promoter=12), staff_of="none")
        async with self.Session() as session:
            row = await session.scalar(select(ShopChannel))
        self.assertEqual(row.status, channels.STATUS_PENDING)
        self.bot.send_message.assert_not_awaited()

    async def test_staff_of_another_shop_is_a_stranger_here(self) -> None:
        await self._run(_membership(admin=True, promoter=13), staff_of=42)
        async with self.Session() as session:
            self.assertEqual((await session.scalar(select(ShopChannel))).status, channels.STATUS_PENDING)

    async def test_removal_marks_the_channel_inactive(self) -> None:
        await self._run(_membership(admin=True, promoter=11), staff_of=None)
        await self._run(_membership(admin=False, promoter=11), staff_of=None)
        async with self.Session() as session:
            self.assertEqual((await session.scalar(select(ShopChannel))).status, channels.STATUS_INACTIVE)


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def test_the_channel_picker_keyboard_may_reach_the_chat(self) -> None:
        keep, fingerprint = keyboard_plan(("bot", 1), pick_keyboard())
        self.assertTrue(keep)
        self.assertIsNotNone(fingerprint)

    async def test_a_notice_button_in_a_channel_does_not_open_a_screen_there(self) -> None:
        message = MagicMock()
        message.chat = SimpleNamespace(type="channel", id=CHAT)
        message.reply = AsyncMock()
        from aiogram.types import Message

        message.__class__ = Message
        callback = SimpleNamespace(data="nto:nv:w:home", message=message, answer=AsyncMock())
        await open_notice_screen(callback, bot=MagicMock())
        message.reply.assert_not_awaited()
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))


class ChannelButtonLabelTests(unittest.TestCase):
    """The «افزودن کانال», «انتخاب کانال» and «انصراف» buttons take their label, premium emoji and colour from
    the bot settings, like every other bot button."""

    def test_defaults_are_green_green_and_red(self) -> None:
        markup = pick_keyboard({})
        pick, cancel = markup.keyboard[0][0], markup.keyboard[1][0]
        self.assertEqual((pick.text, pick.style), ("📣 انتخاب کانال", "success"))
        self.assertIsNotNone(pick.request_chat)
        self.assertEqual((cancel.text, cancel.style), ("❌ انصراف", "danger"))
        add = hub_markup([], {}, shop_id=None).inline_keyboard[0][0]
        self.assertEqual((add.text, add.style, add.callback_data), ("➕ افزودن کانال", "success", CB_ADD))

    def test_edited_labels_keep_their_premium_emoji_and_colour(self) -> None:
        emoji = MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="5368324170671202286")
        ui = {
            "btn_channel_pick": pack_rich_text("🔥 کانالت را انتخاب کن", [emoji]),
            "btn_channel_add": pack_rich_text("🔥 کانال جدید", [emoji]),
            "btn_channel_cancel": "بیخیال",
            "btn_style_channel_pick": "primary",
        }
        pick, cancel = (row[0] for row in pick_keyboard(ui).keyboard)
        self.assertEqual((pick.text.strip(), pick.icon_custom_emoji_id, pick.style),
                         ("کانالت را انتخاب کن", "5368324170671202286", "primary"))
        self.assertEqual((cancel.text, cancel.style), ("بیخیال", "danger"))
        add = hub_markup([], ui, shop_id=None).inline_keyboard[0][0]
        self.assertEqual((add.text.strip(), add.icon_custom_emoji_id), ("کانال جدید", "5368324170671202286"))
        self.assertTrue(is_pick_cancel(ui, "بیخیال"))
        self.assertTrue(is_pick_cancel(ui, "انصراف"))
        self.assertFalse(is_pick_cancel(ui, "@mychannel"))

    def test_the_labels_are_editable_in_settings_for_owner_and_shops(self) -> None:
        from app.services.button_styles import CATALOG_BY_ID
        from app.services.settings_button_labels import button_label_subs

        for include_platform in (True, False):
            keys = {key for _sub, _title, fields in button_label_subs(include_platform=include_platform) for key, _l, _k in fields}
            self.assertTrue({"btn_channel_add", "btn_channel_pick", "btn_channel_cancel"} <= keys)
        self.assertTrue({"channel_add", "channel_pick", "channel_cancel"} <= set(CATALOG_BY_ID))


if __name__ == "__main__":
    unittest.main()
