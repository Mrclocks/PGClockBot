"""Shop staff reply keyboards: the plans menu is static and nothing is offered without a shop profile."""

from __future__ import annotations

import unittest


class ResellerReplyAclTests(unittest.TestCase):
    def test_plans_static_on_reply(self):
        from app.bot.keyboards import reseller_plans_list_keyboard, reseller_plans_reply_keyboard

        flat = [b.text for row in reseller_plans_reply_keyboard().keyboard for b in row]
        self.assertIn("➕ پلن جدید", flat)
        self.assertIn("⬅️ بازگشت", flat)

        class P:
            id = 1
            name = "Demo"
            is_active = True
            price = 1000

        texts = [b.text for row in reseller_plans_list_keyboard([P()]).inline_keyboard for b in row]
        self.assertTrue(any("Demo" in t for t in texts))
        self.assertFalse(any("پلن جدید" in t for t in texts))

    def test_map_without_profile_forges_nothing(self):
        from app.bot.keyboards import reply_action_map

        mapping = reply_action_map(
            "reseller",
            ui={"btn_back": "⬅️ بازگشت", "btn_menu_home": "🏠 منوی اصلی"},
            include_submenus=True,
            is_reseller_bot=True,
            profile=None,
        )
        self.assertNotIn("⚙️ تنظیمات فروشگاه", mapping)
        self.assertNotIn("💎 پلن‌های فروش", mapping)


if __name__ == "__main__":
    unittest.main()
