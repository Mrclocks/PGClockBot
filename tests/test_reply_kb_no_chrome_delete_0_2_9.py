"""Reply keyboard + 4-square menu icon must never be cleared by chrome tip-delete."""

from __future__ import annotations

import inspect
import re
import unittest


class ReplyKeyboardChromeDeleteGuards(unittest.TestCase):
    def test_reseller_apply_never_deletes_reply_chrome(self):
        from app.bot.handlers import reply_nav

        src = inspect.getsource(reply_nav.open_reseller_apply)
        self.assertIn("present_inline_only", src)
        self.assertNotIn("chrome.delete", src)
        self.assertIsNone(re.search(r"await chrome\.delete", src))

    def test_attach_reply_keyboard_documents_ios_menu_icon(self):
        from app.bot import tg_utils

        doc = inspect.getdoc(tg_utils.attach_reply_keyboard) or ""
        self.assertIn("Never delete", doc)
        self.assertIn("4-square", doc)


if __name__ == "__main__":
    unittest.main()
