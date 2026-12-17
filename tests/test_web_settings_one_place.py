"""Every setting of the web panel's settings pages is edited on one page only."""

from __future__ import annotations

import unittest
from collections import defaultdict

from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.users import SETTINGS_TABS, keys_for_tab


def _pages_per_key(tabs: list) -> dict[str, list[str]]:
    pages: dict[str, list[str]] = defaultdict(list)
    for tab in tabs:
        for key in keys_for_tab(tab[0]):
            pages[key].append(tab[0])
    return pages


class OnePlacePerSettingTests(unittest.TestCase):
    def test_no_owner_setting_is_on_two_pages(self) -> None:
        twice = {key: pages for key, pages in _pages_per_key(SETTINGS_TABS).items() if len(pages) > 1}
        self.assertEqual(twice, {})

    def test_no_shop_setting_is_on_two_pages(self) -> None:
        twice = {key: pages for key, pages in _pages_per_key(RESELLER_SETTINGS_TABS).items() if len(pages) > 1}
        self.assertEqual(twice, {})

    def test_button_colours_live_on_the_colours_page(self) -> None:
        for key in ("btn_style_guides", "btn_style_terms_entry", "btn_style_terms_buy_user"):
            with self.subTest(key=key):
                self.assertIn(key, keys_for_tab("colors"))
                self.assertNotIn(key, keys_for_tab("guides") | keys_for_tab("limits"))

    def test_the_guide_list_button_text_lives_with_the_other_button_texts(self) -> None:
        self.assertIn("btn_guides", keys_for_tab("buttons"))
        self.assertNotIn("btn_guides", keys_for_tab("guides"))


if __name__ == "__main__":
    unittest.main()
