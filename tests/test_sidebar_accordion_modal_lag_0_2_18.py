"""v0.2.18 — modal close jump."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")


class ModalCloseJumpTests(unittest.TestCase):
    def test_finish_close_blurs_focus_inside_modal(self):
        start = JS.index("function finishCloseModal")
        end = JS.index("function closeModal", start)
        body = JS[start:end]
        self.assertIn("activeElement", body)
        self.assertIn("blur", body)
        self.assertIn("el.contains(ae)", body)


if __name__ == "__main__":
    unittest.main()
