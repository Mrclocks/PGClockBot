"""v4.2.0 — bot plan flows aligned with unified web modal (audience → kind)."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYBOARDS_SRC = (ROOT / "app/bot/keyboards.py").read_text(encoding="utf-8")


class ShopKindFlowTests(unittest.TestCase):
    def test_shop_kind_callbacks(self):
        src = (ROOT / "app/bot/handlers/shop.py").read_text(encoding="utf-8")
        self.assertIn("shop:kind:fixed", src)
        self.assertIn("shop:kind:trial", src)
        self.assertIn("shop:kind:custom", src)
        self.assertIn("shop:kind:wholesale", src)
        self.assertIn("shop_kind_keyboard", src)

    def test_shop_kind_keyboard_builder(self):
        self.assertIn("def shop_kind_keyboard", KEYBOARDS_SRC)
        self.assertIn("shop:kind:fixed", KEYBOARDS_SRC)
        self.assertIn("shop:kind:trial", KEYBOARDS_SRC)
        self.assertIn("shop:kind:custom", KEYBOARDS_SRC)
        self.assertIn("shop:kind:wholesale", KEYBOARDS_SRC)

    def test_shop_reply_keyboard_chrome_only(self):
        import app.bot.keyboards as kb

        ui = {"btn_back": "⬅️ بازگشت", "btn_menu_home": "🏠 منوی اصلی"}
        markup = kb.shop_reply_keyboard(ui)
        actions = kb.reply_action_map("user", ui=ui, include_submenus=True)
        resolved = [
            actions.get(b.text) for row in markup.keyboard for b in row
        ]
        # Plan kinds are inline under the message; the reply KB is back/home only.
        self.assertEqual(resolved, [kb.REPLY_ACTION_BACK, kb.REPLY_ACTION_HOME])
        self.assertNotIn(kb.REPLY_ACTION_SHOP_CUSTOM, resolved)

    def test_plans_keyboard_inline_back(self):
        self.assertIn("back_callback", KEYBOARDS_SRC)
        self.assertIn("shop:list", KEYBOARDS_SRC)


if __name__ == "__main__":
    unittest.main()
