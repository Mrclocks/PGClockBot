"""Navigation exits: «🏠 منوی اصلی» and an added «بازگشت» remove their message, and their label and color
can be set from the bot settings of every menu."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from aiogram.types import InlineKeyboardMarkup

from app.bot import chat_screen
from app.bot.command_catalog import settings_entries
from app.bot.handlers import admin_settings
from app.bot import keyboards as kb
from app.bot.handlers.button_colors import parse_request
from app.bot.handlers.settings_labels import label_color_rows, labels_home_panel
from app.bot.screen_settings import using_screen_settings
from app.db.models import BotUser
from app.services.button_styles import grouped_catalog
from app.services.chat_records import keep_sent
from app.services.main_menu_button import MAIN_MENU_CALLBACK, MAIN_MENU_KEEP_CALLBACK
from app.services.settings_button_labels import (
    ADMIN_NAV_SUB,
    RESELLER_NAV_SUB,
    button_label_subs,
    label_subs_for,
)
from tests.chat_sim import ChatSim
from tests.postgres_support import add_rows

CUSTOMER = 11
NAV_KEYS = {"btn_menu_home", "btn_back"}


def _callbacks(markup: InlineKeyboardMarkup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class NavigationLabelsTests(unittest.TestCase):
    def _nav_keys(self, audience: str, *, include_platform: bool) -> set[str]:
        groups = label_subs_for(audience, button_label_subs(include_platform=include_platform))
        return {key for _sub, _title, fields in groups for key, *_ in fields} & NAV_KEYS

    def test_every_menu_of_the_owner_offers_the_navigation_labels(self) -> None:
        for audience in ("user", "admin", "reseller"):
            with self.subTest(audience=audience):
                self.assertEqual(self._nav_keys(audience, include_platform=True), NAV_KEYS)

    def test_settings_search_finds_each_navigation_label_once(self) -> None:
        entries = list(settings_entries(admin_settings.SECTIONS, callback_prefix="adm", base_path="⚙️"))
        for key in NAV_KEYS:
            with self.subTest(key=key):
                self.assertEqual(len([entry for entry in entries if entry.terms == key]), 1)

    def test_a_shop_gets_them_for_its_customers_and_its_panel_but_has_no_admin_panel(self) -> None:
        self.assertEqual(self._nav_keys("user", include_platform=False), NAV_KEYS)
        self.assertEqual(self._nav_keys("reseller", include_platform=False), NAV_KEYS)
        self.assertEqual(label_subs_for("admin", button_label_subs(include_platform=False)), [])


class NavigationColorLinksTests(unittest.TestCase):
    def test_the_labels_screen_links_to_the_colors(self) -> None:
        for prefix, audience in (("adm", "a"), ("res", "r")):
            with self.subTest(prefix=prefix):
                _text, markup = labels_home_panel(prefix, button_label_subs(include_platform=prefix == "adm"))
                self.assertIn(f"bcl:{audience}:g", _callbacks(markup))

    def test_the_navigation_group_opens_the_color_of_home_and_back(self) -> None:
        for sub_id, for_reseller in (("btn_nav", False), (ADMIN_NAV_SUB, False), (RESELLER_NAV_SUB, True)):
            with self.subTest(sub_id=sub_id):
                rows = label_color_rows("labels", sub_id, for_reseller=for_reseller)
                request = parse_request(rows[0][0].callback_data)
                assert request is not None
                _name, items = grouped_catalog(for_reseller=for_reseller)[request.group_index]
                self.assertTrue({"home", "back"} <= {item["id"] for item in items})

    def test_other_groups_get_no_color_link(self) -> None:
        self.assertEqual(label_color_rows("labels", "btn_main", for_reseller=False), [])
        self.assertEqual(label_color_rows("pay", "btn_nav", for_reseller=False), [])


class HomeButtonLookTests(unittest.TestCase):
    def test_home_has_its_own_color_and_keeps_the_back_color_until_set(self) -> None:
        self.assertEqual(kb.home_button({"btn_style_back": "danger"}).style, "danger")
        self.assertEqual(kb.home_button({"btn_style_back": "danger", "btn_style_home": "success"}).style, "success")

    def test_the_automatic_main_menu_button_follows_the_configured_label_and_color(self) -> None:
        ui = {"btn_menu_home": "🏡 خانه", "btn_style_home": "primary"}
        with using_screen_settings(ui):
            button = chat_screen.configured_main_menu_button()
        self.assertEqual((button.text, button.style, button.callback_data), ("🏡 خانه", "primary", MAIN_MENU_CALLBACK))

    def test_a_record_gets_the_main_menu_that_leaves_it_in_place(self) -> None:
        with using_screen_settings({}), keep_sent():
            button = chat_screen.configured_main_menu_button()
        self.assertEqual(button.callback_data, MAIN_MENU_KEEP_CALLBACK)


class ExitRemovesItsMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6721)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [BotUser(id=CUSTOMER, telegram_id=7211, referral_code="c21", wallet_balance=10_000)])
            await session.commit()
        await self.sim.type("/start")

    def _last_bot(self):
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    async def _wrong_amount(self):
        prompt = self._last_bot()
        await self.sim._tap(prompt, f"adm:users:wcredit:{CUSTOMER}")
        await self.sim.type("abc")
        return prompt, self._last_bot()

    def _visible_ids(self) -> set[int]:
        return {shown.message_id for shown in self.sim.telegram.visible()}

    async def test_main_menu_removes_the_error_and_the_closed_step_prompt(self) -> None:
        prompt, error = await self._wrong_amount()
        await self.sim._tap(error, MAIN_MENU_CALLBACK)
        visible = self._visible_ids()
        self.assertNotIn(error.message_id, visible)
        self.assertNotIn(prompt.message_id, visible)
        self.assertIn("پنل ادمین", self._last_bot().text)

    async def test_back_draws_the_screen_into_the_error_and_removes_the_prompt(self) -> None:
        prompt, error = await self._wrong_amount()
        await self.sim._tap(error, error.inline[0][0][1])
        card = self._last_bot()
        self.assertEqual(card.message_id, error.message_id)
        self.assertIn(f"adm:users:wcredit:{CUSTOMER}", [data for row in card.inline for _, data in row])
        self.assertNotIn(prompt.message_id, self._visible_ids())

    async def test_the_main_menu_under_a_record_leaves_the_record(self) -> None:
        record = self._last_bot()
        await self.sim._tap(record, MAIN_MENU_KEEP_CALLBACK)
        self.assertIn(record.message_id, self._visible_ids())
        # The same message under the ordinary button goes.
        await self.sim._tap(record, MAIN_MENU_CALLBACK)
        self.assertNotIn(record.message_id, self._visible_ids())

    async def test_the_admin_panel_labels_reach_the_navigation_colors(self) -> None:
        panel = self._last_bot()
        await self.sim._tap(panel, f"adm:st:sub:labels:{ADMIN_NAV_SUB}")
        fields = self._last_bot()
        await self.sim.tap("🎨 رنگ دکمه‌های ناوبری")
        colors = self._last_bot()
        self.assertEqual(colors.message_id, fields.message_id)
        labels = " ".join(colors.buttons())
        self.assertIn("بازگشت", labels)
        self.assertIn("منوی اصلی", labels)


if __name__ == "__main__":
    unittest.main()
