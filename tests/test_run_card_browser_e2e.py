"""REAL browser E2E: a running job shows a ring or bar that fills, and a message preview looks like Telegram."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-ds.css", "panel-look.css", "dial.css")
PAGE = """{% from "_ds.html" import run_card, restart_progress %}{% from "_message_buttons.html" import message_preview %}
<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head><body><main class="main ds">
{{ run_card('repair', 'نصب دوباره', 40, meta='نسخهٔ فعلی') }}
<div class="restart">{{ restart_progress('unused') }}</div>
<textarea id="text">سلام</textarea><div class="ds-card ds-card-flush">{{ message_preview('#text') }}</div>
<div class="ds-card"><div class="msg-btns"><div class="msg-btns-rows"></div><button type="button" class="ds-add">افزودن</button></div></div>
</main></body></html>"""


class RunCardTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        from app.api.app import templates

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        file = Path(folder.name) / "page.html"
        file.write_text(templates.env.from_string(PAGE).render(
            sheets=[(STATIC / name).as_uri() for name in SHEETS]), encoding="utf-8")
        driver = sync_playwright()
        browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
        self.page.goto(file.as_uri())

    def style(self, selector: str, name: str) -> str:
        return self.page.evaluate("([s, n]) => getComputedStyle(document.querySelector(s))[n]", [selector, name])

    def lit(self, selector: str) -> int:
        """How much of a dial is lit, in percent."""
        return int(self.page.evaluate("s => getComputedStyle(document.querySelector(s)).getPropertyValue('--p')", selector))

    def test_the_ring_follows_the_percent_and_ends_with_a_tick(self) -> None:
        ring = self.page.locator(".run-ring").bounding_box()
        self.assertEqual((round(ring["width"]), round(ring["height"])), (112, 112))
        self.page.evaluate("() => document.querySelector('[data-repair-fill]').style.setProperty('--p', '40')")
        self.assertEqual(self.lit(".run-ring"), 40)
        self.assertTrue(self.page.locator("[data-repair-percent]").is_visible())
        self.assertFalse(self.page.locator(".run-ok").is_visible())
        self.page.evaluate("() => { document.querySelector('[data-repair-hero]').dataset.tone = 'ok'; }")
        self.assertTrue(self.page.locator(".run-ok").is_visible())
        self.assertFalse(self.page.locator("[data-repair-percent]").is_visible())
        self.page.evaluate("() => { document.querySelector('[data-repair-hero]').dataset.tone = 'err'; }")
        self.assertTrue(self.page.locator(".run-bad").is_visible())
        self.assertEqual(self.lit(".run-ring"), 100, "a finished ring is whole in its colour")

    def test_the_restart_bar_fills_from_the_right(self) -> None:
        shown = self.page.evaluate("""() => {
          document.querySelectorAll('.restart [hidden]').forEach((el) => { el.hidden = false; });
          const fill = document.querySelector('[data-restart-fill]');
          fill.style.setProperty('--p', '25');
          const bar = fill.parentElement.getBoundingClientRect(), box = fill.getBoundingClientRect();
          return { height: bar.height, part: Math.round((bar.right - box.left) / bar.width * 100) }; }""")
        self.assertEqual(shown, {"height": 8, "part": 25})

    def test_a_coloured_key_is_solid_with_white_words_and_no_line_hangs_over_the_add_button(self) -> None:
        self.page.evaluate("""() => { const row = document.querySelector('.tg-keys');
          row.innerHTML = '<div class="tg-key-row"><span class="tg-key" data-tone="danger">x</span></div>'; }""")
        self.assertEqual(self.style(".tg-key", "color"), "rgb(255, 255, 255)")
        widths = [self.page.locator(name).bounding_box()["width"] for name in (".tg-bubble", ".tg-keys")]
        self.assertEqual(widths[0], widths[1])
        self.assertEqual(self.style(".ds-add", "borderTopWidth"), "0px")
        self.assertNotEqual(self.style(".ds-add", "backgroundColor"), "rgba(0, 0, 0, 0)")


if __name__ == "__main__":
    unittest.main()
