"""The one palette of the panel, the Mini App and the guide, measured in Chromium (DESIGN_SYSTEM.md §4)."""

from __future__ import annotations

import base64
import unittest

from tests.test_ui_polish_browser_e2e import WEB, _launch, _Pages
from tests.test_window_head_glass_browser_e2e import PIXELS, _contrast

PANEL_SHEETS = ("panel.css", "panel-nav-modes.css", "panel-ds.css", "panel-look.css", "panel-rows.css", "toast.css")
SIDEBAR = """<div class="shell"><aside class="sidebar" id="side"><nav class="areas"><a class="area-item" id="rest" href="#a">خانه</a>
<a class="area-item is-active" id="chosen" href="#b">مالی</a></nav></aside><main class="main ds"></main></div>"""
PANEL_ERROR = '<div class="save-toast is-on" data-tone="err" id="error">نشد</div>'
MENU = """<div class="ds"><div class="date-pop" id="menu" style="top:100px;left:100px"><div class="date-pop-head"><button class="icon-btn" id="arrow">›</button></div></div></div>
<div class="row-actions-menu is-ported" style="position:fixed;top:400px;left:600px"><a class="btn" id="row" href="#c">ویرایش</a></div>
<div class="ui-select-menu is-ported" style="position:fixed;top:400px;left:900px;display:block;visibility:visible;opacity:1;pointer-events:auto"><button id="choice">ثابت</button></div>"""
TABS = """<nav class="section-tabs" style="position:fixed;top:500px;left:600px"><a class="active" id="open-tab" href="#d">سفارش‌ها</a><a href="#e">گزارش</a></nav>
<a class="btn" id="main-button" style="position:fixed;top:600px;left:600px" href="#f">ذخیره</a>"""
FLOATING = """<div class="card" id="card"><div class="side-search"><div class="side-search-results" id="results"></div></div><div class="sc-tip" id="tip">۳ سفارش</div>
<table class="table-list-sm li-tap is-selecting"><thead><tr><th><div class="ui-select ui-select-sm open"><button class="ui-select-toggle" id="sort">جدیدترین</button></div></th></tr></thead>
<tbody><tr class="is-bulk-selected" id="picked"><td class="li-title"><span class="person-tag" id="trust">اعتماد ۷۰</span></td></tr></tbody></table></div>"""
MINI_ERROR = '<div class="toast is-error" id="error">نشد</div>'
# What a colour is for, and its name in the panel, the Mini App and the guide (which has no status colours).
SAME = {
    "page": ("--background", "--background", "--bg"),
    "text": ("--foreground", "--foreground", "--ink"),
    "card": ("--card", "--surface", "--card"),
    "field": ("--control-bg", "--surface-2", None),
    "line": ("--border", "--line", "--line"),
    "quiet text": ("--muted-fg", "--hint", "--sub"),
    "link": ("--brand-fg", "--brand-fg", "--link"),
    "good": ("--ok-text", "--ok", None),
    "warning": ("--warn-text", "--warn", None),
    "danger": ("--danger-text", "--danger", None),
    "chosen part": ("--seg-on", "--seg-on", None),
    "tint": ("--tint", "--tint", None),
    "window": ("--sheet-bg", "--sheet-bg", "--sheet"),
}
GROUNDS = ("page", "card", "field", "window")
WORDS = ("text", "quiet text", "link", "good", "warning", "danger")
READ = """(names) => {
  const ctx = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', { willReadFrequently: true });
  const probe = document.body.appendChild(document.createElement('i'));
  return Object.fromEntries(Object.entries(names).map(([role, name]) => {
    probe.style.color = ''; probe.style.color = `var(${name})`;
    ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = getComputedStyle(probe).color; ctx.fillRect(0, 0, 1, 1);
    return [role, [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3)];
  }));
}"""
PAINT = """(id) => {
  const ctx = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', { willReadFrequently: true });
  const read = (colour) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = colour; ctx.fillRect(0, 0, 1, 1); return [...ctx.getImageData(0, 0, 1, 1).data]; };
  const own = getComputedStyle(document.getElementById(id));
  return { ground: read(own.backgroundColor), words: read(own.color) };
}"""


def _page(sheets: tuple[str, ...], body: str) -> str:
    links = "".join(f'<link rel="stylesheet" href="/static/{name}">' for name in sheets)
    return (f'<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width">{links}</head><body>{body}</body></html>')


class PaletteTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        guide = next((WEB / "static" / "guide").rglob("guide*.css")).relative_to(WEB / "static").as_posix()
        pages = {"panel": _page(PANEL_SHEETS, SIDEBAR + PANEL_ERROR + MENU + f'<div class="ds">{TABS}</div>'), "floating": _page(PANEL_SHEETS, FLOATING), "mini": _page(("miniapp.css",), MINI_ERROR), "guide": _page((guide,), "")}
        self.server = _Pages({f"/{name}/{theme}": html.replace("THEME", theme) for name, html in pages.items() for theme in ("light", "dark")})
        self.server.start()
        self.addCleanup(self.server.stop)
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)

    def open(self, path: str):
        page = self.browser.new_page(viewport={"width": 1280, "height": 844}, reduced_motion="reduce", color_scheme=path.rsplit("/", 1)[1])
        self.addCleanup(page.close)
        page.goto(f"http://127.0.0.1:{self.server.port}{path}")
        return page

    def test_the_panel_the_mini_app_and_the_guide_share_every_colour(self) -> None:
        for theme in ("light", "dark"):
            seen = [self.open(f"/{name}/{theme}").evaluate(READ, {role: names[i] for role, names in SAME.items() if names[i]})
                    for i, name in enumerate(("panel", "mini", "guide"))]
            for other in seen[1:]:
                for role, colour in other.items():
                    with self.subTest(theme=theme, role=role):
                        self.assertEqual(colour, seen[0][role])

    def test_every_word_colour_is_readable_on_every_ground(self) -> None:
        for theme in ("light", "dark"):
            colours = self.open(f"/panel/{theme}").evaluate(READ, {role: names[0] for role, names in SAME.items()})
            for ground in GROUNDS:
                for word in WORDS:
                    with self.subTest(theme=theme, ground=ground, word=word):
                        self.assertGreaterEqual(_contrast(colours[word], colours[ground]), 4.5)

    def test_a_refusal_is_solid_and_readable_in_the_panel_and_the_mini_app(self) -> None:
        for path in ("/panel/light", "/panel/dark", "/mini/light", "/mini/dark"):
            with self.subTest(path=path):
                seen = self.open(path).evaluate(PAINT, "error")
                self.assertEqual(seen["ground"][3], 255)
                self.assertGreaterEqual(_contrast(seen["words"][:3], seen["ground"][:3]), 4.5)

    def test_the_done_message_is_readable_over_a_white_picture_and_over_black(self) -> None:
        for path, message, small in (("/panel", "save-toast", "toast-sub"), ("/mini", "toast", "")):
            for theme in ("light", "dark"):
                for ground in ("#ffffff", "#000000"):
                    with self.subTest(path=path, theme=theme, ground=ground):
                        page = self.open(f"{path}/{theme}")
                        page.evaluate("""([message, small, ground]) => { document.body.innerHTML = `<div style="position:fixed;inset:0;background:${ground}"></div>
                          <div class="${message}" id="done"><span style="padding-inline:40px">ذخیره شد<small class="${small}" id="about">پلن</small></span></div>`; }""", [message, small, ground])
                        page.wait_for_timeout(400)
                        box = page.locator("#done").bounding_box()
                        shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
                        under = page.evaluate(PIXELS, [shot, {"glass": [box["x"] + 30, box["y"] + box["height"] / 2]}])["glass"]
                        self.assertNotEqual(under, [255, 255, 255] if theme == "dark" else [0, 0, 0])
                        self.assertGreaterEqual(_contrast(page.evaluate(PAINT, "about")["words"][:3], under), 4.5)

    def test_a_row_under_the_pointer_is_weaker_than_the_chosen_one_in_the_sidebar(self) -> None:
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                page = self.open(f"/panel/{theme}")
                chosen = page.evaluate(PAINT, "chosen")["ground"][3]
                page.hover("#rest")
                page.wait_for_timeout(400)
                under = page.evaluate(PAINT, "rest")["ground"][3]
                self.assertGreater(under, 0)
                self.assertLess(under, chosen)

    def test_what_shows_for_a_moment_is_told_apart_from_what_is_under_it(self) -> None:
        def over(colour: list[int], under: list[int]) -> list[int]:
            return [round(own * colour[3] / 255 + ground * (1 - colour[3] / 255)) for own, ground in zip(colour, under)]

        for theme in ("light", "dark"):
            page = self.open(f"/floating/{theme}")
            named = page.evaluate(READ, {"page": "--background", "card": "--card", "menu": "--menu-bg"})
            for part in ("results", "tip"):
                with self.subTest(theme=theme, part=part):
                    self.assertEqual(page.evaluate(PAINT, part)["ground"], [*named["menu"], 255])
            row = over(page.evaluate(PAINT, "picked")["ground"], named["card"])
            for ground in ("page", "card"):
                with self.subTest(theme=theme, part="picked row", ground=ground):
                    self.assertGreater(_contrast(row, named[ground]), 1.08)
            tag = page.evaluate(PAINT, "trust")
            with self.subTest(theme=theme, part="tag on a picked row"):
                body = over(tag["ground"], row)
                self.assertGreaterEqual(_contrast(over(tag["words"], body), body), 4.5)
            with self.subTest(theme=theme, part="open sort button"):
                self.assertGreater(_contrast(page.evaluate(PAINT, "sort")["ground"][:3], named["page"]), 1.08)

    def test_what_stands_on_a_menu_is_told_apart_from_it(self) -> None:
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                page = self.open(f"/panel/{theme}")
                menu = page.evaluate(PAINT, "menu")["ground"]
                for part in ("arrow", "row", "choice"):
                    page.hover(f"#{part}")
                    page.wait_for_timeout(400)
                    red, green, blue, alpha = page.evaluate(PAINT, part)["ground"]
                    seen = [round(own * alpha / 255 + under * (1 - alpha / 255)) for own, under in zip((red, green, blue), menu)]
                    self.assertGreater(_contrast(seen, menu), 1.08, part)

    def test_the_pointer_keeps_an_open_tab_as_it_is_and_a_main_button_readable(self) -> None:
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                page = self.open(f"/panel/{theme}")
                before = page.evaluate(PAINT, "open-tab")
                page.hover("#open-tab")
                page.wait_for_timeout(400)
                self.assertEqual(page.evaluate(PAINT, "open-tab"), before)
                page.hover("#main-button")
                page.wait_for_timeout(400)
                seen = page.evaluate(PAINT, "main-button")
                self.assertGreaterEqual(_contrast(seen["words"][:3], seen["ground"][:3]), 4.5)


if __name__ == "__main__":
    unittest.main()
