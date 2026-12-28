"""The /start message is edited with the other bot message texts, in both bots and on the web."""

from __future__ import annotations

import unittest

from app.bot.handlers import admin_settings, reseller_settings
from app.services.message_variables import domain_settings_href
from app.services.users import keys_for_tab


def _bot_places(sections: dict[str, dict], key: str) -> list[tuple[str, str]]:
    return [
        (section_id, sub[0])
        for section_id, section in sections.items()
        for sub in section.get("subs") or []
        if isinstance(sub[2], (list, tuple)) and any(field[0] == key for field in sub[2])
    ]


class WelcomeTextPlacementTests(unittest.TestCase):
    def test_both_bots_edit_it_under_message_texts_only(self) -> None:
        for module in (admin_settings, reseller_settings):
            self.assertEqual(_bot_places(module.SECTIONS, "welcome_text"), [("texts", "texts")])

    def test_web_saves_it_from_the_message_texts_tab_only(self) -> None:
        self.assertIn("welcome_text", keys_for_tab("messages"))
        self.assertNotIn("welcome_text", keys_for_tab("welcome"))

    def test_the_variables_page_links_to_where_it_is_edited(self) -> None:
        self.assertEqual(domain_settings_href("user", "/shop-settings"), "/shop-settings?tab=messages")


if __name__ == "__main__":
    unittest.main()
