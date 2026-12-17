"""Every «پشتیبانی» button looks like the main-menu one of the bot that shows it."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.methods import EditMessageReplyMarkup, SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import chat_screen
from app.bot import keyboards as kb
from app.bot.handlers import services as service_handlers
from app.bot.screen_settings import using_screen_settings
from app.db.models import Base, BotUser, ResellerProfile, ResellerSetting
from app.services import sender_settings
from app.services.rich_text import pack_rich_text
from app.services.support_button import (
    SUPPORT_BUTTON_LABEL,
    SUPPORT_HOME_CALLBACK,
    SUPPORT_NOTICE_CALLBACK,
    support_button,
    support_markup,
    with_configured_support,
)
from app.services.users import clear_settings_cache
from tests.postgres_support import scoped_async_engine

ICON = "5368324170671202286"
SHOP_UI = {
    # As the bot stores a label typed with a premium emoji: the emoji becomes the button's icon.
    "btn_support": pack_rich_text(
        "🎧 پشتیبانی فروشگاه",
        [MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id=ICON)],
    ),
    "btn_style_support": "success",
}
PLAIN_UI = {"btn_support": "پشتیبانی ما", "btn_style_support": "danger"}


def only_button(markup: InlineKeyboardMarkup) -> InlineKeyboardButton:
    return markup.inline_keyboard[0][0]


class SupportButtonLookTests(unittest.TestCase):
    def test_the_button_takes_the_main_menu_label_colour_and_icon(self) -> None:
        button = support_button(SHOP_UI)
        self.assertEqual(button.text, "پشتیبانی فروشگاه")
        self.assertEqual((button.style, button.icon_custom_emoji_id), ("success", ICON))
        self.assertEqual(button.callback_data, SUPPORT_NOTICE_CALLBACK)

    def test_without_settings_it_has_the_default_main_menu_look(self) -> None:
        button = support_button()
        self.assertEqual((button.text, button.style), (SUPPORT_BUTTON_LABEL, "primary"))

    def test_notice_buttons_are_dressed_and_back_buttons_are_left_alone(self) -> None:
        back = InlineKeyboardButton(text="بازگشت", callback_data=SUPPORT_HOME_CALLBACK)
        markup = InlineKeyboardMarkup(inline_keyboard=[support_markup().inline_keyboard[0], [back]])
        dressed = with_configured_support(markup, PLAIN_UI)
        self.assertEqual((only_button(dressed).text, only_button(dressed).style), ("پشتیبانی ما", "danger"))
        self.assertEqual(only_button(dressed).callback_data, SUPPORT_NOTICE_CALLBACK)
        self.assertIs(dressed.inline_keyboard[1][0], back)

    def test_a_support_button_staff_put_under_a_message_keeps_their_label_and_colour(self) -> None:
        composed = InlineKeyboardButton(text="تماس با ما", callback_data=SUPPORT_NOTICE_CALLBACK, style="danger")
        markup = InlineKeyboardMarkup(inline_keyboard=[[composed]])
        self.assertIs(with_configured_support(markup, PLAIN_UI), markup)

    def test_a_markup_without_support_is_returned_as_is(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="x:1")]])
        self.assertIs(with_configured_support(markup, PLAIN_UI), markup)

    def test_the_main_menu_support_button_has_the_support_colour(self) -> None:
        menu = kb.main_menu("user", ui={**PLAIN_UI, "menu_order": "support"})
        button = next(b for row in menu.inline_keyboard for b in row if b.callback_data == "support:home")
        self.assertEqual((button.text, button.style), ("پشتیبانی ما", "danger"))


class OutgoingSupportButtonTests(unittest.IsolatedAsyncioTestCase):
    async def sent_markup(self, method) -> InlineKeyboardMarkup:
        make_request = AsyncMock(return_value=True)
        await chat_screen.screen_requests(make_request, SimpleNamespace(id=777), method)
        return make_request.await_args.args[1].reply_markup

    async def test_a_screen_in_an_update_uses_that_bots_settings(self) -> None:
        with using_screen_settings(PLAIN_UI):
            markup = await self.sent_markup(SendMessage(chat_id=-5, text="t", reply_markup=support_markup()))
        self.assertEqual(only_button(markup).text, "پشتیبانی ما")

    async def test_a_notice_from_a_job_uses_the_sending_bots_settings(self) -> None:
        lookup = AsyncMock(return_value=SHOP_UI)
        with patch.object(chat_screen, "sending_bot_settings", lookup):
            markup = await self.sent_markup(SendMessage(chat_id=-5, text="t", reply_markup=support_markup()))
        lookup.assert_awaited_once_with(777)
        self.assertEqual((only_button(markup).text, only_button(markup).style), ("پشتیبانی فروشگاه", "success"))

    async def test_an_edit_of_the_buttons_is_dressed_too(self) -> None:
        with using_screen_settings(PLAIN_UI):
            markup = await self.sent_markup(
                EditMessageReplyMarkup(chat_id=-5, message_id=1, reply_markup=support_markup())
            )
        self.assertEqual(only_button(markup).style, "danger")

    async def test_a_message_without_support_never_reads_settings(self) -> None:
        lookup = AsyncMock()
        plain = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="x:1")]])
        with patch.object(chat_screen, "sending_bot_settings", lookup):
            await self.sent_markup(SendMessage(chat_id=-5, text="t", reply_markup=plain))
        lookup.assert_not_awaited()


class HeldCardSupportTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_held_service_card_shows_the_main_support_button(self) -> None:
        callback = SimpleNamespace(message=MagicMock())
        edit = AsyncMock()
        with patch.object(service_handlers, "safe_edit_text", edit):
            await service_handlers._show_held_service(callback, SimpleNamespace(pg_username="a1"), "r", SHOP_UI)
        button = edit.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual((button.text, button.style, button.icon_custom_emoji_id), ("پشتیبانی فروشگاه", "success", ICON))
        self.assertEqual(button.callback_data, SUPPORT_HOME_CALLBACK)


SHOP_USER, SHOP_BOT_ID, OTHER_BOT_ID, PLATFORM_BOT_ID = 41, 900111, 900222, 900333


class SendingBotSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(self.engine, expire_on_commit=False)
        async with maker() as session:
            session.add(BotUser(id=SHOP_USER, telegram_id=4100, referral_code="s41", role="reseller"))
            await session.flush()
            session.add(ResellerProfile(user_id=SHOP_USER, is_active=True, bot_telegram_id=SHOP_BOT_ID))
            session.add(ResellerSetting(reseller_user_id=SHOP_USER, key="btn_support", value="پشتیبانی فروشگاه"))
            await session.commit()
        settings = SimpleNamespace(bot_token=f"{PLATFORM_BOT_ID}:token")
        for patcher in (
            patch.object(sender_settings, "SessionLocal", maker),
            patch.object(sender_settings, "get_settings", return_value=settings),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        sender_settings.clear_sender_cache()
        clear_settings_cache()

    async def asyncTearDown(self) -> None:
        sender_settings.clear_sender_cache()
        clear_settings_cache()
        await self.engine.dispose()

    async def test_a_shop_bot_gets_its_own_shops_settings(self) -> None:
        ui = await sender_settings.sending_bot_settings(SHOP_BOT_ID)
        self.assertEqual(ui["btn_support"], "پشتیبانی فروشگاه")

    async def test_the_platform_bot_gets_the_platform_settings(self) -> None:
        ui = await sender_settings.sending_bot_settings(PLATFORM_BOT_ID)
        self.assertNotEqual(ui["btn_support"], "پشتیبانی فروشگاه")

    async def test_an_unknown_bot_gets_no_shops_settings(self) -> None:
        self.assertIsNone(await sender_settings.sending_bot_settings(OTHER_BOT_ID))


if __name__ == "__main__":
    unittest.main()
