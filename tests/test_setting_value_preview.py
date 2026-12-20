"""Settings field buttons show the saved value; secrets only say whether they are set."""

from __future__ import annotations

import unittest

from app.bot.handlers import admin_settings
from app.bot.secret_fields import SECRET
from app.services.rich_text import pack_rich_text
from app.services.setting_value_preview import BUTTON_PREVIEW_CHARS, EMPTY_MARK, value_preview


class ValuePreviewTests(unittest.TestCase):
    def test_short_text_is_shown_on_one_line(self) -> None:
        self.assertEqual(value_preview("سلام\n  دنیا"), "سلام دنیا")

    def test_long_text_is_cut(self) -> None:
        shown = value_preview("الف" * 40)
        self.assertEqual(len(shown), BUTTON_PREVIEW_CHARS)
        self.assertTrue(shown.endswith("…"))

    def test_empty_value_shows_a_dash(self) -> None:
        self.assertEqual(value_preview(None), EMPTY_MARK)
        self.assertEqual(value_preview("   "), EMPTY_MARK)

    def test_numbers_use_persian_digits(self) -> None:
        self.assertEqual(value_preview("120", is_number=True), "۱۲۰")

    def test_rich_text_shows_its_plain_text(self) -> None:
        self.assertEqual(value_preview(pack_rich_text("خوش آمدید")), "خوش آمدید")


class FieldButtonTests(unittest.TestCase):
    def test_text_field_shows_its_saved_value(self) -> None:
        button = admin_settings._field_button({"shop_title": "فروشگاه من"}, "shop_title", "نام فروشگاه", "text")
        self.assertEqual(button.text, "✏️ نام فروشگاه: فروشگاه من")
        self.assertEqual(button.callback_data, "adm:st:edit:shop_title")

    def test_secret_field_never_shows_its_value(self) -> None:
        button = admin_settings._field_button({"bbc_api_key": "sk-live-123"}, "bbc_api_key", "کلید API", SECRET)
        self.assertNotIn("sk-live-123", button.text)

    def test_number_field_shows_persian_digits(self) -> None:
        button = admin_settings._field_button({"trial_days": "3"}, "trial_days", "روز", "number")
        self.assertEqual(button.text, "✏️ روز: ۳")


class SectionHeadingTests(unittest.TestCase):
    def test_every_plain_section_says_what_it_holds(self) -> None:
        for sec_id, sec in admin_settings.SECTIONS.items():
            if sec.get("kind") or sec_id == admin_settings.APPEARANCE_SECTION:
                continue
            with self.subTest(section=sec_id):
                heading = admin_settings._section_heading(sec)
                self.assertNotIn(admin_settings.SECTION_HINT_FALLBACK, heading)
                self.assertIn(sec["title"], heading)


if __name__ == "__main__":
    unittest.main()
