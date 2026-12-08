"""Premium / custom emoji on message-body settings + button icons."""

from __future__ import annotations

import unittest

from aiogram.types import MessageEntity

from app.services.rich_text import (
    MESSAGE_RICH_KEYS,
    TERMS_RICH_KEYS,
    button_icon_custom_emoji_id,
    is_button_label_key,
    is_message_rich_key,
    outbound_setting_text,
    pack_rich_text,
    pack_setting_from_message,
    rich_plain_text,
    unpack_rich_text,
)


class MessageRichKeysTests(unittest.TestCase):
    def test_covers_user_facing_bodies(self):
        required = {
            "welcome_text",
            "shop_title",
            "guide_text",
            "faq_text",
            "support_text",
            "referral_text",
            "force_join_msg",
            "purchase_success_text",
            "wallet_success_text",
            "payment_reject_text",
            "card_pay_text",
            "psp_pay_text",
            "qr_caption",
            "shop_maintenance_text",
            "admin_daily_report_template",
            "stars_title",
            "stars_description",
        }
        self.assertTrue(required <= MESSAGE_RICH_KEYS)
        self.assertTrue(TERMS_RICH_KEYS <= MESSAGE_RICH_KEYS)

    def test_button_labels_not_message_rich(self):
        # btn_* are not MESSAGE_RICH_KEYS — they use icon_custom_emoji_id instead.
        self.assertFalse(is_message_rich_key("btn_buy"))
        self.assertFalse(is_message_rich_key("btn_menu_home"))
        self.assertTrue(is_button_label_key("btn_buy"))
        self.assertTrue(is_button_label_key("btn_menu_home"))


class OutboundSettingTextTests(unittest.TestCase):
    def test_plain_uses_format_message_card(self):
        text, kw = outbound_setting_text("سلام", title="عنوان")
        self.assertIn("عنوان", text)
        self.assertIn("سلام", text)
        self.assertEqual(kw, {})

    def test_packed_custom_emoji_returns_entities(self):
        # "Hi😀" with custom emoji on the emoji (UTF-16 length 2)
        body = "Hi😀"
        ent = MessageEntity(
            type="custom_emoji", offset=2, length=2, custom_emoji_id="99"
        )
        packed = pack_rich_text(body, [ent])
        text, kw = outbound_setting_text(packed, title="T")
        self.assertTrue(text.startswith("T\n"))
        self.assertIn("entities", kw)
        self.assertEqual(kw.get("parse_mode"), None)
        self.assertEqual(kw["entities"][0].custom_emoji_id, "99")
        # Title prefix shifts entity offsets
        self.assertGreater(kw["entities"][0].offset, 2)

    def test_shop_title_raw_preserves_premium_emoji_no_hardcoded_prefix(self):
        title_body = "کلاک🐸"
        ent = MessageEntity(
            type="custom_emoji", offset=4, length=2, custom_emoji_id="pepe1"
        )
        packed = pack_rich_text(title_body, [ent])
        text, kw = outbound_setting_text("<b>بدنه</b> پیام", title_raw=packed)
        # Only the title is premium: the card stays HTML so the body's own tags still render.
        self.assertEqual(kw, {})
        self.assertIn('کلاک<tg-emoji emoji-id="pepe1">🐸</tg-emoji>', text)
        self.assertIn("<b>بدنه</b> پیام", text)

    def test_premium_title_and_body_are_sent_as_entities(self):
        title = pack_rich_text("T🐸", [MessageEntity(type="custom_emoji", offset=1, length=2, custom_emoji_id="t1")])
        body = pack_rich_text("B😀", [MessageEntity(type="custom_emoji", offset=1, length=2, custom_emoji_id="b1")])
        text, kw = outbound_setting_text(body, title_raw=title)
        self.assertIsNone(kw["parse_mode"])
        self.assertEqual([e.custom_emoji_id for e in kw["entities"]], ["t1", "b1"])
        self.assertTrue(text.startswith("T🐸\n"))

    def test_plain_shop_title_is_exact_setting(self):
        from app.services.formatting import format_message

        text, kw = outbound_setting_text(
            "بدنه پیام",
            title_raw="کلاک بات",
        )
        self.assertEqual(kw, {})
        self.assertEqual(text, format_message("کلاک بات", "بدنه پیام"))

    def test_home_render_has_no_hardcoded_title_emoji(self):
        from pathlib import Path

        src = Path("app/bot/handlers/start.py").read_text(encoding="utf-8")
        self.assertNotIn('title_prefix="✨ ', src)
        self.assertNotIn('title_prefix="🛠 ', src)
        self.assertNotIn('f"✨ {title_plain}"', src)

    def test_pack_setting_from_message_message_and_button_keys(self):
        class Msg:
            text = "x😀"
            entities = [
                MessageEntity(
                    type="custom_emoji", offset=1, length=2, custom_emoji_id="1"
                )
            ]

        packed = pack_setting_from_message("welcome_text", Msg())
        plain, ents = unpack_rich_text(packed)
        self.assertEqual(plain, "x😀")
        self.assertTrue(ents)
        packed_btn = pack_setting_from_message("btn_buy", Msg())
        self.assertTrue(packed_btn.startswith("\x1eRICH1:"))
        self.assertEqual(rich_plain_text(packed_btn), "x😀")
        self.assertEqual(button_icon_custom_emoji_id(packed_btn), "1")
        packed_shop = pack_setting_from_message("shop_title", Msg())
        self.assertTrue(packed_shop.startswith("\x1eRICH1:"))


class SettingsPostSaveNavTests(unittest.TestCase):
    def test_admin_settings_save_has_no_dual_back(self):
        from pathlib import Path

        src = Path("app/bot/handlers/admin_settings.py").read_text(encoding="utf-8")
        self.assertIn("_finish_settings_text_edit", src)
        self.assertIn("_keep_settings_nav", src)
        # Old dual-back confirmation must be gone
        self.assertNotIn(
            '[InlineKeyboardButton(text="بازگشت", callback_data=jump)]',
            src,
        )
        self.assertNotIn(
            '[InlineKeyboardButton(text="⬅️ بازگشت", callback_data="adm:st:hub")],',
            src,
        )


if __name__ == "__main__":
    unittest.main()
