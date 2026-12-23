"""REAL browser E2E: rows inside a card. Every two switches have a line between them, also with a hidden input
in the list, and «تنظیمات بیشتر» stands in the middle of its row at the bottom of the card."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from tests.test_delete_reason_browser_e2e import _launch

WEB = Path(__file__).resolve().parents[1] / "app" / "web"
SHEETS = ("panel.css", "panel-nav-modes.css", "panel-ds.css")
PAGE = """{% from "_ds.html" import ds_switch %}
<!doctype html><html lang="fa" dir="rtl" data-theme="dark"><head><meta charset="utf-8" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head>
<body><main class="main ds"><div class="ds-card" id="card">
<div class="ds-rows"><input type="hidden" name="a" />{{ ds_switch('one', 'یک') }}
<input type="hidden" name="b" /><input type="hidden" name="c" />{{ ds_switch('two', 'دو') }}{{ ds_switch('three', 'سه') }}</div>
<details class="ds-acc" id="more"><summary><span class="ds-acc-title">تنظیمات بیشتر</span></summary>
<div class="form-stack" id="body"><div class="ui-switch-list">{{ ds_switch('four', 'چهار') }}</div>
<div class="ui-switch-list" id="next">{{ ds_switch('five', 'پنج') }}</div></div></details>
</div></main></body></html>"""
PROBE = """() => {
  const box = (el) => el.getBoundingClientRect();
  const card = box(document.getElementById('card')), more = document.getElementById('more');
  const title = box(more.querySelector('.ds-acc-title'));
  const rows = [...document.querySelectorAll('.ds-rows > .ui-switch-row')].map((el) => {
    const style = getComputedStyle(el); return [style.borderTopStyle, parseFloat(style.paddingTop)]; });
  const closed = { above: title.top - box(more).top, below: card.bottom - title.bottom, rows };
  more.open = true;
  const body = box(document.getElementById('body')), opened = box(document.getElementById('card'));
  return { ...closed, left: body.left - opened.left, right: opened.right - body.right,
    next: getComputedStyle(document.getElementById('next')).borderTopStyle };
}"""


class CardRowTests(unittest.TestCase):
    def _measure(self, width: int) -> dict:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        env = Environment(loader=FileSystemLoader(WEB / "templates"), autoescape=True)
        html = env.from_string(PAGE).render(sheets=[(WEB / "static" / name).as_uri() for name in SHEETS])
        with tempfile.TemporaryDirectory() as tmp:
            page_file = Path(tmp) / "page.html"
            page_file.write_text(html, encoding="utf-8")
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": width, "height": 800})
                    page.goto(page_file.as_uri())
                    return page.evaluate(PROBE)
                finally:
                    browser.close()

    def test_lines_and_centring_on_phone_and_desktop(self) -> None:
        for width in (320, 390, 1280):
            with self.subTest(width=width):
                seen = self._measure(width)
                self.assertEqual(seen["rows"], [["none", 0], ["dashed", 12], ["dashed", 12]])
                self.assertAlmostEqual(seen["above"], seen["below"], delta=1)
                self.assertAlmostEqual(seen["left"], seen["right"], delta=0.5)
                self.assertGreater(seen["left"], 8)
                self.assertEqual(seen["next"], "dashed")


if __name__ == "__main__":
    unittest.main()
