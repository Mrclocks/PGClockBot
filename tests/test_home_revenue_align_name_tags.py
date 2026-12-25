"""Home revenue RTL align + the width of the name column."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class HomeRevenueAlignTests(unittest.TestCase):
    def test_revenue_uses_ltr_span_not_dd_dir(self):
        finance = (ROOT / "app/web/templates/_finance_reports.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("<small>درآمد</small>", finance)
        self.assertIn('<span dir="ltr">{{ active.revenue | money }}</span>', finance)
        self.assertNotIn('<dd dir="ltr">', finance)

    def test_metrics_css_keeps_start_alignment(self):
        css = (ROOT / "app/web/static/panel.css").read_text(encoding="utf-8")
        block = css.split(".home-period-metrics dd {", 1)[1].split("}", 1)[0]
        self.assertIn("text-align: start", block)


class NameColumnTests(unittest.TestCase):
    def test_the_name_column_has_room_for_a_name(self):
        css = (ROOT / "app/web/static/panel.css").read_text(encoding="utf-8")
        col = css.split("td.col-name {", 1)[1].split("}", 1)[0]
        self.assertIn("min-width: 11.5rem", col)


if __name__ == "__main__":
    unittest.main()
