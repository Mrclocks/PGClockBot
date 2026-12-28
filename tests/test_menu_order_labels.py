"""The bot's menu-order editors show a Persian label for every menu item, never the raw key."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.handlers import admin_settings, reseller_settings
from app.bot.keyboards import DEFAULT_MENU_ORDER, SHOP_MENU_ORDER
from app.services.connection_status_texts import CONNECTION_STATUS_MENU_KEY
from app.services.main_menu_items import ITEM_LABELS

SHOP_HIDDEN_KEYS = {"reseller_apply", "miniapp"}


class MenuOrderLabelTests(unittest.IsolatedAsyncioTestCase):
    def test_every_platform_menu_item_has_a_persian_label(self) -> None:
        for key in DEFAULT_MENU_ORDER:
            with self.subTest(key=key):
                label = ITEM_LABELS.get(key, "")
                self.assertTrue(label)
                self.assertIsNone(re.search(r"[A-Za-z]", label), label)

    def test_every_shop_menu_item_has_a_persian_label(self) -> None:
        for key in SHOP_MENU_ORDER:
            if key in SHOP_HIDDEN_KEYS:
                continue
            with self.subTest(key=key):
                label = ITEM_LABELS.get(key, "")
                self.assertTrue(label)
                self.assertIsNone(re.search(r"[A-Za-z]", label), label)

    async def test_platform_editor_shows_the_connection_status_item_by_its_persian_name(self) -> None:
        edit = AsyncMock()
        callback = SimpleNamespace(message=SimpleNamespace(edit_text=edit))
        order = f"shop,services,{CONNECTION_STATUS_MENU_KEY},wallet"
        with patch.object(admin_settings, "get_all_settings", AsyncMock(return_value={"menu_order": order})):
            await admin_settings._render_menu_order(callback, object(), "adm:st:hub")
        texts = [button.text for row in edit.call_args.kwargs["reply_markup"].inline_keyboard for button in row]
        self.assertIn("✅ وضعیت اتصال", texts)
        self.assertNotIn(CONNECTION_STATUS_MENU_KEY, " ".join(texts))

    async def test_platform_editor_lists_hidden_items_to_show_them_with_one_tap(self) -> None:
        edit = AsyncMock()
        callback = SimpleNamespace(message=SimpleNamespace(edit_text=edit))
        with patch.object(admin_settings, "get_all_settings", AsyncMock(return_value={"menu_order": "shop,services"})):
            await admin_settings._render_menu_order(callback, object(), "adm:st:hub")
        buttons = {
            button.text: button.callback_data
            for row in edit.call_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        }
        self.assertEqual(buttons["⬜️ کیف پول"], "adm:st:menu:vis:wallet:1")
        self.assertEqual(buttons["✅ سرویس‌ها"], "adm:st:menu:vis:services:0")
        self.assertEqual(buttons["✅ خرید"], "adm:st:menu:vis:shop:0")

    async def test_shop_editor_shows_and_hides_with_one_tap_and_never_offers_the_reseller_button(self) -> None:
        callback = SimpleNamespace(message=object())
        with (
            patch.object(reseller_settings, "get_all_settings", AsyncMock(return_value={"menu_order": "services,shop"})),
            patch.object(reseller_settings, "shop_catalog", AsyncMock(return_value=SHOP_MENU_ORDER)),
            patch.object(reseller_settings, "safe_edit_text", AsyncMock()) as edit,
        ):
            await reseller_settings._render_menu_order(callback, object(), 5, back="res:st:sec:menu")
        buttons = {
            button.text: button.callback_data
            for row in edit.call_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        }
        self.assertEqual(buttons["✅ سرویس‌ها"], "res:st:menu:rm:services")
        self.assertEqual(buttons["⬜️ کیف پول"], "res:st:menu:add:wallet")
        self.assertEqual(buttons["✅ خرید"], "res:st:menu:rm:shop")
        self.assertNotIn("res:st:menu:add:reseller_apply", buttons.values())


if __name__ == "__main__":
    unittest.main()
