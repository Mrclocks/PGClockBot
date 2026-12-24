"""Open menus stay on the screen, close on scroll and answer the keyboard; text on a solid button is always light.

The real panel.css, panel-ds.css, panel-look.css, menu-place.js and panel.js run in Chromium.
"""

from __future__ import annotations

import asyncio
import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

OPTIONS = "".join(f'<option value="{n}">گزینهٔ شمارهٔ {n}</option>' for n in range(5))
SPACER = '<div class="test-air"></div>'
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8">
<style>.test-air {{ height: 900px; }}</style>
<link rel="stylesheet" href="/static/panel.css"><link rel="stylesheet" href="/static/panel-ds.css">
<link rel="stylesheet" href="/static/panel-look.css"></head><body><main class="main ds">
<button class="btn" id="b1">ذخیره</button>
{SPACER}<label class="form-field">رنگ<select name="c">{OPTIONS}</select></label>{SPACER}
</main><script src="/static/menu-place.js"></script><script src="/static/panel.js"></script></body></html>"""

OPEN_AT = """(top) => {
  const button = document.querySelector('.ui-select-toggle');
  window.scrollBy(0, button.getBoundingClientRect().top - top);
  return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => {
    button.click();
    const menu = document.querySelector('.ui-select-menu.is-ported');
    menu.style.animation = 'none';
    const m = menu.getBoundingClientRect(), b = button.getBoundingClientRect();
    done({ above: m.bottom <= b.top, gap: m.bottom <= b.top ? b.top - m.bottom : m.top - b.bottom,
           top: m.top, bottom: m.bottom, view: innerHeight });
  })));
}"""
IS_OPEN = "() => Boolean(document.querySelector('.ui-select.open'))"
SOLID_TEXT = """(brand) => {
  document.documentElement.dataset.brand = brand;
  return getComputedStyle(document.getElementById('b1')).color;
}"""


def _check() -> dict:
    from playwright.sync_api import sync_playwright

    pages = _Pages({"/p": PAGE})
    pages.start()
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 700})
            page.goto(f"http://127.0.0.1:{pages.port}/p")
            page.wait_for_selector(".ui-select-toggle")
            solid = {b: page.evaluate(SOLID_TEXT, b) for b in ("orange", "blue", "green", "purple", "pink", "teal")}
            high = page.evaluate(OPEN_AT, 120)
            page.evaluate("() => window.scrollBy(0, 80)")
            page.wait_for_timeout(120)
            after_scroll = page.evaluate(IS_OPEN)
            low = page.evaluate(OPEN_AT, 600)
            page.keyboard.press("Escape")
            after_escape = page.evaluate(IS_OPEN)
            page.focus(".ui-select-toggle")
            page.keyboard.press("ArrowDown")
            page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            chosen = page.evaluate("() => document.querySelector('select[data-ui-select]').value")
            focused = page.evaluate("() => document.activeElement.className")
        finally:
            browser.close()
    return dict(solid=solid, high=high, low=low, after_scroll=after_scroll, after_escape=after_escape,
                chosen=chosen, focused=focused)


class MenusAndSolidText(unittest.IsolatedAsyncioTestCase):
    async def test_menus_and_solid_text(self) -> None:
        got = await asyncio.to_thread(_check)
        for brand, colour in got["solid"].items():
            self.assertEqual(colour, "rgb(255, 255, 255)", brand)
        self.assertFalse(got["high"]["above"])
        self.assertTrue(got["low"]["above"])
        for box in (got["high"], got["low"]):
            self.assertAlmostEqual(box["gap"], 8, delta=1)
            self.assertGreaterEqual(box["top"], 8)
            self.assertLessEqual(box["bottom"], box["view"] - 8)
        self.assertFalse(got["after_scroll"], "a scrolled page closes the menu")
        self.assertFalse(got["after_escape"])
        self.assertEqual(got["chosen"], "1")
        self.assertIn("ui-select-toggle", got["focused"])
