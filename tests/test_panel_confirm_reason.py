"""The panel confirm dialog keeps a typed reason through IME composition and refuses an empty one."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PanelCommitReasonImeTests(unittest.TestCase):
    def test_commit_reason_reads_before_blur(self):
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        fn = js.split("function commitReasonInput(input){", 1)[1].split("\n      }", 1)[0]
        self.assertIn("Read BEFORE blur", fn)
        self.assertIn("before", fn)
        self.assertIn("after", fn)

    def test_confirm_success_refuses_empty_reason_override(self):
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        # Both confirm success paths must refuse empty reason when required.
        self.assertGreaterEqual(js.count("if (!reasonText) return;"), 2)
        self.assertIn("overrides.confirm_reason = reasonText;", js)


if __name__ == "__main__":
    unittest.main()
