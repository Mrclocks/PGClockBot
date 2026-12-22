"""The update tab ships no inline script; its behavior lives in panel.js."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class UpdateUiLivesInPanelJsTests(unittest.TestCase):
    def test_update_template_has_no_inline_script(self):
        html = (ROOT / "app/web/templates/_settings_update.html").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("<script", html.lower())
        self.assertIn('id="upd-root"', html)
        self.assertIn('id="upd-start"', html)

    def test_panel_js_boots_update_tab(self):
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        self.assertIn("initPanelUpdateTab", js)
        self.assertIn("/update/start", js)
        self.assertIn("X-CSRF-Token", js)
        self.assertIn("csrf_token", js)
        self.assertIn("panelFetch", js)
        self.assertIn("panelReadJson", js)


if __name__ == "__main__":
    unittest.main()
