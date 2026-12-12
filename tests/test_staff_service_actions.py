"""The staff service card already shows the link, so its menu has no separate «لینک سرویس» button."""
from __future__ import annotations

import unittest

from aiogram.types import InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.bot.handlers import reseller_customer_services as shop_services


def callbacks(markup: InlineKeyboardMarkup) -> list[str]:
    return [button.callback_data or "" for row in markup.inline_keyboard for button in row]


class StaffServiceActionsTests(unittest.TestCase):
    def test_the_owners_service_menu_has_no_link_button(self) -> None:
        data = callbacks(kb.admin_user_service_actions(5, 7))
        self.assertFalse(any("svclink" in item for item in data))
        self.assertIn("adm:users:svcrenew:5:7", data)
        self.assertIn("adm:users:svcs:5", data)

    def test_the_shop_owners_service_menu_has_no_link_button(self) -> None:
        data = callbacks(shop_services._service_actions(5, 7))
        self.assertFalse(any("svclink" in item for item in data))
        self.assertTrue(any(item.endswith(":svcrenew:5:7") for item in data))


if __name__ == "__main__":
    unittest.main()
