"""The settings editors and ticket screens use the bot's own «بازگشت»; wallet choices carry the method's premium icon."""
from __future__ import annotations

import unittest

from aiogram.types import MessageEntity

from app.bot.handlers.button_colors import groups_view
from app.bot.handlers.ticket_close import close_menu_markup
from app.bot.screen_settings import using_screen_settings
from app.services.payment_destinations import inline_picker_markup
from app.services.rich_text import pack_rich_text

CUSTOM_BACK = "↪️ برگرد"
PREMIUM_CRYPTO = pack_rich_text("💎 رمزارز", [MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="555")])
WALLETS = [
    {"id": "a", "asset": "USDT", "network": "TRC20", "address": "T1"},
    {"id": "b", "asset": "TON", "network": "TON", "address": "U2"},
]


def last_row_text(markup) -> str:
    return markup.inline_keyboard[-1][0].text


class EditorBackButtonTests(unittest.TestCase):
    def test_the_color_editor_shows_the_configured_back_label(self) -> None:
        with using_screen_settings({"btn_back": CUSTOM_BACK}):
            _text, markup = groups_view([], "a")
        self.assertEqual(last_row_text(markup), CUSTOM_BACK)

    def test_the_ticket_close_menu_shows_the_configured_back_label(self) -> None:
        with using_screen_settings({"btn_back": CUSTOM_BACK}):
            markup = close_menu_markup(7)
        self.assertEqual(last_row_text(markup), CUSTOM_BACK)


class WalletPickerIconTests(unittest.TestCase):
    def test_each_wallet_gets_the_crypto_buttons_premium_icon(self) -> None:
        markup = inline_picker_markup("crypto", WALLETS, order_id=3, prefix="pay", ui={"btn_pay_crypto": PREMIUM_CRYPTO})
        buttons = [row[0] for row in markup.inline_keyboard]
        self.assertEqual([b.icon_custom_emoji_id for b in buttons], ["555", "555"])
        self.assertEqual([b.text for b in buttons], ["USDT · TRC20", "TON · TON"])

    def test_without_a_premium_icon_the_plain_emoji_stays(self) -> None:
        markup = inline_picker_markup("crypto", WALLETS, order_id=3, prefix="pay", ui={"btn_pay_crypto": "💎 رمزارز"})
        button = markup.inline_keyboard[0][0]
        self.assertIsNone(button.icon_custom_emoji_id)
        self.assertEqual(button.text, "💎 USDT · TRC20")


if __name__ == "__main__":
    unittest.main()
