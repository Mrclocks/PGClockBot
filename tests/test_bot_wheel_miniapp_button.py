"""The bot's wheel menu opens the Mini App's wheel screen, only while this bot's Mini App is open."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.bot.handlers import loyalty
from app.services.users import set_shop_reseller_id

SHOP_URL = "https://mini.example.com/miniapp/s/abcdefghijklmnop/"


def _buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row]


class WheelMiniAppButtonTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self) -> None:
        set_shop_reseller_id(None)

    def test_the_menu_opens_the_wheel_screen_of_the_given_mini_app(self) -> None:
        markup = loyalty._wheel_spin_keyboard(can_spin=True, ui={}, miniapp_url=SHOP_URL + "#wheel")
        [app_button] = [b for b in _buttons(markup) if b.web_app is not None]
        self.assertEqual(app_button.web_app.url, SHOP_URL + "#wheel")
        self.assertEqual(app_button.text, loyalty.WHEEL_MINIAPP_LABEL)
        self.assertIsNone(getattr(app_button, "icon_custom_emoji_id", None))
        callbacks = [b.callback_data for b in _buttons(markup)]
        self.assertIn("loy:wheel:spin", callbacks)
        self.assertIn("loy:wheel:hub", callbacks)

    def test_without_an_open_mini_app_there_is_no_mini_app_button(self) -> None:
        markup = loyalty._wheel_spin_keyboard(can_spin=False, ui={}, miniapp_url="")
        self.assertFalse(any(b.web_app is not None for b in _buttons(markup)))

    async def test_a_shop_bot_links_its_own_mini_app_and_the_platform_its_own(self) -> None:
        lookup = AsyncMock(side_effect=lambda _s, shop_id: SHOP_URL if shop_id == 55 else "")
        with patch.object(loyalty, "sender_miniapp_url", lookup):
            set_shop_reseller_id(55)
            self.assertEqual(await loyalty.wheel_miniapp_url(object()), SHOP_URL + "#wheel")
            set_shop_reseller_id(None)
            self.assertEqual(await loyalty.wheel_miniapp_url(object()), "")
        self.assertEqual([call.args[1] for call in lookup.await_args_list], [55, None])


if __name__ == "__main__":
    unittest.main()
