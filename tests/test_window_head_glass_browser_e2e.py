"""A window's round buttons wear the header's glass and its head shows what scrolls under it, measured in Chromium (DESIGN_SYSTEM.md §4)."""

from __future__ import annotations

import base64
import re
import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

ROWS = '<div class="ground" style="height:300px;background:rgb(255,0,0);flex:0 0 auto"></div>' * 6
CLOSE = '<button type="button" class="icon-btn" aria-label="بستن" data-modal-close>×</button>'


def _links(*names: str) -> str:
    return "".join(f'<link rel="stylesheet" href="/static/{name}">' for name in names)


PANEL = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
{_links("panel.css", "panel-nav-modes.css", "panel-ds.css", "panel-look.css", "panel-rows.css")}</head><body>
<div class="shell"><main class="main ds" id="main"></main></div><div class="topbar-brand" id="bar"></div>
<div class="ui-modal ds" id="win" hidden><div class="ui-modal-backdrop" data-modal-close></div><div class="ui-modal-panel" role="dialog">
<div class="ui-modal-head"><h2>عنوان</h2>{CLOSE}</div>{ROWS}</div></div><script src="/static/panel.js"></script></body></html>"""
MINI = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
{_links("miniapp.css")}</head><body><nav class="tabbar" id="bar"></nav><div class="sheet" id="win"><button class="sheet-backdrop"></button>
<div class="sheet-panel"><div class="sheet-head"><h2>عنوان</h2>{CLOSE}</div>{ROWS}</div></div></body></html>"""
LOOK = """([head, scroller]) => {
  document.querySelector(scroller).scrollTop = 200;
  const box = document.querySelector(head), close = box.querySelector('.icon-btn'), bar = getComputedStyle(document.getElementById('bar'));
  const own = getComputedStyle(close), ground = getComputedStyle(box, '::before'), r = box.getBoundingClientRect(), c = close.getBoundingClientRect();
  return { same: ['backdropFilter', 'backgroundImage', 'boxShadow'].map((key) => [own[key], bar[key]]), blur: own.backdropFilter,
           round: c.width === c.height && parseFloat(own.borderRadius) >= (own.borderRadius.endsWith('%') ? 50 : c.width / 2), parent: getComputedStyle(box).backdropFilter, headBlur: ground.backdropFilter, foot: ground.boxShadow,
           at: { head: [r.left + r.width / 2 - 90, r.top + r.height / 2], close: [c.left + 9, c.top + c.height / 2], body: [r.left + r.width / 2, r.bottom + 60] } };
}"""
PIXELS = """async ([src, points]) => {
  const img = new Image(); img.src = src; await img.decode();
  const canvas = document.createElement('canvas'); canvas.width = img.width; canvas.height = img.height;
  const ctx = canvas.getContext('2d'); ctx.drawImage(img, 0, 0);
  return Object.fromEntries(Object.entries(points).map(([name, [x, y]]) => [name, [...ctx.getImageData(Math.round(x), Math.round(y), 1, 1).data].slice(0, 3)]));
}"""


# The approved glass of the header and the bottom bar (DESIGN_SYSTEM.md §4), the same in the panel and the Mini App.
APPROVED_GLASS = {
    "light": ("linear-gradient(rgba(255, 255, 255, 0.42), rgba(255, 255, 255, 0.2))", "blur(8px) saturate(2) brightness(1.03)"),
    "dark": ("linear-gradient(rgba(72, 72, 80, 0.36), rgba(30, 30, 34, 0.38))", "blur(8px) saturate(2) brightness(0.85)"),
}
READABLE = 7


def _contrast(one: tuple[int, ...] | list[int], other: tuple[int, ...] | list[int]) -> float:
    def light(colour: tuple[int, ...] | list[int]) -> float:
        parts = [c / 255 / 12.92 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in colour]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    low, high = sorted((light(one), light(other)))
    return (high + 0.05) / (low + 0.05)


def _redness(pixel: list[int]) -> int:
    return pixel[0] - max(pixel[1], pixel[2])


class WindowHeadGlassTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        self.server = _Pages({f"/{name}/{theme}": html.replace("THEME", theme)
                              for name, html in (("panel", PANEL), ("mini", MINI)) for theme in ("light", "dark")})
        self.server.start()
        self.addCleanup(self.server.stop)
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)

    def look(self, path: str, *, lite: bool = False, still: bool = False, ground: str = "") -> tuple[dict, dict]:
        page = self.browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
        self.addCleanup(page.close)
        if still:
            page.context.new_cdp_session(page).send(
                "Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-transparency", "value": "reduce"}]})
        # The panel reads its theme from here before anything else.
        page.add_init_script(f"localStorage.setItem('panel-theme', '{path.rsplit('/', 1)[1]}')")
        page.goto(f"http://127.0.0.1:{self.server.port}{path}")
        if lite:
            page.evaluate("() => document.documentElement.classList.add('lite')")
        parts = [".sheet-head", ".sheet-panel"]
        if path.startswith("/panel"):
            page.evaluate("() => window.openModal('win')")
            parts = [".ui-modal-head", ".ui-modal-scroll"]
        page.wait_for_timeout(500)
        if ground:
            page.evaluate("(colour) => document.querySelectorAll('.ground').forEach((row) => { row.style.background = colour; })", ground)
        look = page.evaluate(LOOK, parts)
        words = page.evaluate("(head) => getComputedStyle(document.querySelector(`${head} h2`)).color", parts[0])
        look["title"] = [int(part) for part in re.findall(r"\d+", words)[:3]]
        page.wait_for_timeout(150)
        shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
        return look, page.evaluate(PIXELS, [shot, look["at"]])

    def test_the_close_circle_is_the_header_glass_and_the_head_shows_what_is_under_it(self) -> None:
        for path in ("/panel/light", "/panel/dark", "/mini/light", "/mini/dark"):
            with self.subTest(path=path):
                look, seen = self.look(path)
                for own, bar in look["same"]:
                    self.assertEqual(own, bar)
                self.assertIn("blur(", look["blur"])
                self.assertTrue(look["round"])
                # A blur on the head itself would hide the content from the circle's glass.
                self.assertEqual(look["parent"], "none")
                for part in ("head", "close"):
                    self.assertTrue(40 < _redness(seen[part]) < 150, seen)
                # One line in the colour of every row's line: no white hair of light above it.
                self.assertRegex(look["foot"], r"^rgba?\([^)]*\) 0px -1px 0px 0px inset$")
                self.assertNotIn("255, 255, 255", look["foot"])
                self.assertGreater(_redness(seen["body"]), 200, seen)

    def test_the_title_stays_readable_over_a_blue_button_and_a_white_box(self) -> None:
        for path in ("/panel/light", "/panel/dark", "/mini/light", "/mini/dark"):
            for ground in ("rgb(0, 113, 227)", "rgb(255, 255, 255)"):
                with self.subTest(path=path, ground=ground):
                    look, seen = self.look(path, ground=ground)
                    self.assertGreater(_contrast(seen["head"], look["title"]), READABLE, seen)

    def test_the_header_and_the_bottom_bar_keep_the_approved_glass(self) -> None:
        for path in ("/panel/light", "/panel/dark", "/mini/light", "/mini/dark"):
            with self.subTest(path=path):
                look, _seen = self.look(path)
                (_, blur), (_, ground), _shadow = look["same"]
                self.assertEqual((ground, blur), APPROVED_GLASS[path.rsplit("/", 1)[1]])

    def test_a_weak_phone_and_reduced_transparency_get_a_solid_head(self) -> None:
        for path in ("/panel/light", "/panel/dark", "/mini/light", "/mini/dark"):
            for how in ({"lite": True}, {"still": True}):
                if path.startswith("/mini") and "lite" in how:
                    continue
                with self.subTest(path=path, how=how):
                    look, seen = self.look(path, **how)
                    self.assertEqual((look["blur"], look["headBlur"]), ("none", "none"))
                    self.assertLess(max(_redness(seen["head"]), _redness(seen["close"])), 4, seen)


if __name__ == "__main__":
    unittest.main()
