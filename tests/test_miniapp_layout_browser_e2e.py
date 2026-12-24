"""The Mini App on a narrow phone: one-line shortcut names on equal tiles, a price that never squeezes the plan's name,
and a bottom bar that does not take the colour of what slides under it."""

from __future__ import annotations

import base64
import unittest

from tests.test_floating_header_browser_e2e import TINT
from tests.test_ui_polish_browser_e2e import _launch, _Pages

LABELS = ("خرید سرویس", "تمدید سرویس", "سرویس‌های من", "شارژ کیف پول", "آموزش اتصال", "پشتیبانی", "دعوت و جوایز", "گردونه شانس")
PLAN = "پلن ویژهٔ سه‌ماههٔ خانوادگی"
TILES = "".join(f'<button class="shortcut"><span class="shortcut-icon"></span><span class="shortcut-label">{label}</span></button>'
                for label in LABELS)
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/fonts.css"><link rel="stylesheet" href="/static/miniapp.css"><body>
<main class="view"><div class="shortcut-grid">{TILES}</div>
<div class="plan-list"><label class="plan-option"><input type="radio"><span class="plan-meta"><strong>{PLAN}</strong>
<span class="muted sm">۳۰ روز، ۳۰ گیگ</span></span><span class="plan-price"><s><bdi>۱۵۰٬۰۰۰ تومان</bdi></s> <b><bdi>۱۲۷٬۵۰۰ تومان</bdi></b>
<div class="muted">تخفیف تا ۱۴۰۵/۱۰/۵، ۹:۲۱</div></span></label></div></main>
<nav class="tabbar" id="bar"></nav></body></html>"""
LOOK = """() => {
  const rect = (el) => el.getBoundingClientRect(), lines = (el) => { const range = document.createRange(); range.selectNodeContents(el);
    return new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size; };
  const labels = [...document.querySelectorAll('.shortcut-label')], tiles = [...document.querySelectorAll('.shortcut')];
  const row = document.querySelector('.plan-option');
  return { cut: labels.filter((el) => el.scrollWidth > el.clientWidth || lines(el) > 1).map((el) => el.textContent),
           sizes: [...new Set(tiles.map((el) => `${Math.round(rect(el).width)}x${Math.round(rect(el).height)}`))].length,
           name: lines(row.querySelector('strong')), page: document.documentElement.scrollWidth - innerWidth,
           price: rect(row.querySelector('.plan-price')).left >= rect(row).left };
}"""
SLAB = """() => { const slab = document.createElement('div');
  slab.style.cssText = 'position:fixed;inset:auto 0 0 0;height:140px;background:#0071e3;z-index:1'; document.body.append(slab); }"""


class MiniAppLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        from playwright.sync_api import sync_playwright

        self.server = _Pages({f"/{theme}": PAGE.replace("THEME", theme) for theme in ("light", "dark")})
        self.server.start()
        self.addCleanup(self.server.stop)
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)

    def open(self, theme: str, width: int):
        page = self.browser.new_page(viewport={"width": width, "height": 780}, reduced_motion="reduce")
        page.goto(f"http://127.0.0.1:{self.server.port}/{theme}")
        page.evaluate("() => Promise.all([400, 600, 700].map((weight) => document.fonts.load(`${weight} 12px Vazirmatn`)))")
        return page

    def test_shortcuts_are_one_line_on_equal_tiles_and_a_plan_keeps_its_name(self) -> None:
        for width in (320, 360, 390, 430):
            with self.subTest(width=width):
                look = self.open("light", width).evaluate(LOOK)
                self.assertEqual((look["cut"], look["sizes"], look["page"], look["price"]), ([], 1, 0, True))
                if width == 320:
                    self.assertEqual(look["name"], 1)

    def test_a_solid_button_behind_the_bar_does_not_colour_it(self) -> None:
        for theme in ("light", "dark"):
            page = self.open(theme, 390)
            page.evaluate(SLAB)
            shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
            with self.subTest(theme=theme):
                self.assertLess(page.evaluate(TINT, [shot, "#bar"]), 45)


if __name__ == "__main__":
    unittest.main()
