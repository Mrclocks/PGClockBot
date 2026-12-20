"""REAL browser E2E: the audience filters of the group-message form line up with the field beside them.

The form is rendered from ``broadcast.html`` itself, so a filter that leaves the design system's plain field
structure (label text, one control, a hint) and pushes its box below its neighbour's fails here.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from tests.test_delete_reason_browser_e2e import _launch

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-nav-modes.css", "panel-ds.css")
PHONE = {"width": 430, "height": 900}
# The visible box of each field: the unit wrapper for a number with a unit, else the control itself.
BOXES = """(hidden) => {
  const grid = document.getElementById('bc-days').closest('.ds-grid-2');
  const fields = Array.from(grid.children);
  fields.forEach((el) => { el.hidden = hidden.includes(el.querySelector('input, select').name); });
  const shown = fields.filter((el) => !el.hidden);
  shown.forEach((el) => el.classList.remove('ds-row-alone'));
  if (shown.length % 2) shown[shown.length - 1].classList.add('ds-row-alone');
  return shown.map((el) => {
    const box = (el.querySelector('.ds-unit') || el.querySelector('select')).getBoundingClientRect();
    return {name: el.querySelector('input, select').name, top: box.top, bottom: box.bottom};
  });
}"""


def _filters_html() -> str:
    from app.api.app import templates

    request = NS(url=NS(path="/broadcast"), query_params={}, state=NS(), cookies={}, headers={})
    page = templates.env.get_template("broadcast.html").render(
        request=request, staff={"role": "admin"}, history=[], page_path="/broadcast", is_platform=True,
        audience_plans=[(1, "پلن یک‌ماهه")], days_segments="idle", filter_segments="idle,active",
        days_min=1, days_max=365, flash_ok=None, flash_err=None, csp_nonce="n", csrf_token="TOK",
    )
    grid = re.search(r'<div class="ds-grid-2">\s*(?:(?!<div class="ds-grid-2">).)*?id="bc-days".*?\n      </div>', page, re.S)
    assert grid is not None, "the audience filter grid is missing from broadcast.html"
    return grid.group(0)


class BroadcastFilterAlignmentTests(unittest.TestCase):
    def boxes(self, hidden: list[str]) -> list[dict]:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        links = "".join(f'<link rel="stylesheet" href="{(STATIC / name).as_uri()}" />' for name in SHEETS)
        document = (
            f'<!doctype html><html lang="fa" dir="rtl" data-theme="dark"><head><meta charset="utf-8" />{links}</head>'
            f'<body><main class="main ds"><form>{_filters_html()}</form></main></body></html>'
        )
        with tempfile.TemporaryDirectory() as tmp:
            page_file = Path(tmp) / "page.html"
            page_file.write_text(document, encoding="utf-8")
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport=PHONE)
                    page.goto(page_file.as_uri())
                    return page.evaluate(BOXES, hidden)
                finally:
                    browser.close()

    def assert_side_by_side_aligned(self, first: dict, second: dict) -> None:
        self.assertAlmostEqual(first["top"], second["top"], delta=0.5, msg=f"{first} vs {second}")
        self.assertAlmostEqual(first["bottom"], second["bottom"], delta=0.5, msg=f"{first} vs {second}")

    def test_day_window_and_plan_boxes_sit_on_one_line(self) -> None:
        days, plan, _wallet = self.boxes([])
        self.assertEqual((days["name"], plan["name"]), ("days", "plan_id"))
        self.assert_side_by_side_aligned(days, plan)

    def test_plan_and_wallet_boxes_sit_on_one_line_without_a_day_window(self) -> None:
        plan, wallet = self.boxes(["days"])
        self.assertEqual((plan["name"], wallet["name"]), ("plan_id", "min_wallet"))
        self.assert_side_by_side_aligned(plan, wallet)


if __name__ == "__main__":
    unittest.main()
