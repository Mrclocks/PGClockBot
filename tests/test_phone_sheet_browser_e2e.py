"""Where a phone sheet stands, and what is left of the page behind it while the keyboard is up, measured in Chromium."""

from __future__ import annotations

import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

WIDTH, HEIGHT, HOME_BAR, GAP, HOME_GAP = 390, 844, 34, 8, 24


def _links(*names: str) -> str:
    return "".join(f'<link rel="stylesheet" href="/static/{name}">' for name in names)


def _window(name: str, extra: str = "", body: str = "") -> str:
    return (f'<div class="ui-modal ds {extra}" id="{name}" hidden><div class="ui-modal-backdrop" data-modal-close></div>'
            f'<div class="ui-modal-panel" role="dialog"><div class="ui-modal-head"><h2>عنوان</h2></div>{body}'
            f'<div class="ds-foot"><div class="ds-foot-btns"><button type="button" class="btn">ذخیره</button></div></div></div></div>')


PANEL = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,viewport-fit=cover">
{_links("panel.css", "panel-nav-modes.css", "panel-ds.css", "panel-look.css", "panel-rows.css", "phone-windows.css", "page-wait.css", "assistant.css")}
<style>html {{ --safe-bottom: BARpx !important }}</style></head><body>
<div class="shell"><main class="main ds" id="main"><div style="height:3000px" id="page">صفحه</div></main></div>
<nav class="bottom-dock"><div class="bottom-dock-bar"></div></nav>
<div class="page-dims"><div class="page-dim"></div><div class="page-dim"></div></div>
<div class="asst-dim"></div><section class="asst-win"></section>
{_window("sheet", body='<label class="form-field">نام<input id="field"></label>')}
{_window("ask", "ds-dialog")}
{_window("reason", "ds-dialog", body='<div id="confirm-reason-slot"><textarea></textarea></div>')}
<script src="/static/phone-windows.js"></script><script src="/static/panel.js"></script></body></html>"""
MINI = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width">{_links("miniapp.css")}
<style>html {{ --safe-bottom: {HOME_BAR}px !important }}</style></head><body>
<div class="sheet" id="sheet"><button class="sheet-backdrop"></button><div class="sheet-panel"><div class="sheet-head"><h2>عنوان</h2></div>
<div class="sheet-body"><button class="btn block">ثبت</button></div></div></div></body></html>"""
# WebKit's rule (LocalFrameView::fixedContainerEdges): the fixed box, itself or around what is hit, that is nearly as wide
# as the screen right at its edge gives Safari 26 its toolbar's colour.
EDGES = """() => { const rule = document.createElement('style'); rule.textContent = '* { pointer-events: auto !important }';
  document.head.append(rule);
  const found = [4, innerHeight - 4].map((y) => { for (let el = document.elementFromPoint(innerWidth / 2, y); el; el = el.parentElement) {
    if (['fixed', 'sticky'].includes(getComputedStyle(el).position) && el.getBoundingClientRect().width >= innerWidth * 0.9) return el.className || el.id;
  } return null; });
  rule.remove(); return found; }"""
WATCH = """() => { window.met = new Set(); const probe = %s; const look = () => { probe().filter(Boolean).forEach((name) => met.add(name)); requestAnimationFrame(look); }; look(); }""" % EDGES
BOX = """([id, panel]) => { const box = document.querySelector(`#${id} ${panel}`), r = box.getBoundingClientRect();
  return { left: r.left, right: innerWidth - r.right, bottom: innerHeight - r.bottom, middle: Math.round((r.top + r.bottom) / 2) }; }"""
PAINT = """(sel) => { const paint = document.createElement('canvas').getContext('2d');
  const rgb = (color) => { paint.clearRect(0, 0, 1, 1); paint.fillStyle = color; paint.fillRect(0, 0, 1, 1); return [...paint.getImageData(0, 0, 1, 1).data]; };
  return { page: document.getElementById('page').checkVisibility({ visibilityProperty: true }), scroll: scrollY, height: document.documentElement.scrollHeight,
           ground: [document.documentElement, document.body].map((el) => rgb(getComputedStyle(el).backgroundColor)),
           dim: rgb(getComputedStyle(document.querySelector(sel)).backgroundColor) }; }"""


class PhoneSheetTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        pages = {f"/{theme}/{bar}": PANEL.replace("THEME", theme).replace("BAR", str(bar)) for theme in ("light", "dark") for bar in (0, HOME_BAR)}
        self.server = _Pages({**pages, "/mini": MINI})
        self.server.start()
        self.addCleanup(self.server.stop)
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)

    def open(self, path: str, window: str = ""):
        page = self.browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, reduced_motion="reduce")
        self.addCleanup(page.close)
        page.goto(f"http://127.0.0.1:{self.server.port}{path}")
        if window:
            page.evaluate("() => window.scrollTo(0, 900)")
            page.evaluate("(id) => window.openModal(id)", window)
            page.wait_for_timeout(500)
        return page

    def test_a_sheet_stands_clear_of_the_home_indicator_and_as_low_as_its_sides_without_one(self) -> None:
        for path, window, panel in ((f"/light/{HOME_BAR}", "sheet", ".ui-modal-panel"), (f"/light/{HOME_BAR}", "reason", ".ui-modal-panel"),
                                    ("/light/0", "sheet", ".ui-modal-panel"), ("/mini", "", ".sheet-panel")):
            with self.subTest(path=path, window=window):
                box = self.open(path, window).evaluate(BOX, [window or "sheet", panel])
                self.assertEqual((box["left"], box["right"], box["bottom"]), (GAP, GAP, GAP if path.endswith("/0") else HOME_GAP))

    def test_nothing_fixed_and_wide_ever_meets_the_edges_of_the_screen(self) -> None:
        """While the bar steps aside, a window comes and goes, a question stands over it and the keyboard is up."""
        page = self.browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
        self.addCleanup(page.close)
        page.goto(f"http://127.0.0.1:{self.server.port}/light/{HOME_BAR}")
        bar = "() => { const box = document.querySelector('.bottom-dock-bar').getBoundingClientRect(); return [box.left, innerWidth - box.right, innerHeight - box.bottom]; }"
        self.assertEqual(page.evaluate(bar)[:2], [16, 16], "the bar itself is as wide as ever")
        page.evaluate(WATCH)
        for step in ("openModal('sheet')", "openModal('ask', { stack: true })", "document.querySelector('#ask [data-modal-close]').click()",
                     "document.body.classList.add('kbd-up')", "document.body.classList.remove('kbd-up')",
                     "document.querySelector('#sheet [data-modal-close]').click()"):
            page.evaluate("() => { " + step + " }")
            page.wait_for_timeout(450)
        self.assertEqual(page.evaluate("() => [...met]"), [])
        self.assertGreater(page.evaluate(bar)[2], 0, "and it is back")

    def test_the_dim_covers_the_screen_past_both_edges_and_never_makes_the_page_longer(self) -> None:
        page = self.open(f"/light/{HOME_BAR}")
        tall = page.evaluate("() => document.documentElement.scrollHeight")
        dim = "() => { const box = document.querySelector('.page-dim').getBoundingClientRect(); return [box.top, box.bottom - innerHeight, document.documentElement.scrollHeight, getComputedStyle(document.querySelector('.page-dim')).visibility]; }"
        self.assertEqual(page.evaluate(dim)[3], "hidden")
        page.evaluate("() => { scrollTo(0, 900); openModal('sheet'); }")
        page.wait_for_timeout(300)
        above, below, height, shown = page.evaluate(dim)
        self.assertLess(above, -100)
        self.assertGreater(below, 100)
        self.assertEqual((height, shown), (tall, "visible"))
        page.evaluate("() => scrollTo(0, 5000)")
        page.wait_for_timeout(100)
        self.assertLess(page.evaluate(dim)[0], -100, "it goes with the page")
        self.assertEqual(page.evaluate(dim)[2], tall)

    def test_the_page_is_where_it_was_after_the_keyboard_of_a_window_moved_it(self) -> None:
        page = self.open(f"/light/{HOME_BAR}", "sheet")
        page.evaluate("() => scrollTo(0, 1338)")
        page.evaluate("() => document.querySelector('#sheet [data-modal-close]').click()")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("() => scrollY"), 900)
        page.evaluate("() => scrollTo(0, 1000)")
        page.wait_for_timeout(600)
        self.assertEqual(page.evaluate("() => scrollY"), 900, "the keyboard on its way down moves it once more")
        page.evaluate("() => scrollTo(0, 1200)")
        page.wait_for_timeout(500)
        self.assertEqual(page.evaluate("() => scrollY"), 1200, "after that the page is the reader's")

    def test_a_question_stays_in_the_middle(self) -> None:
        box = self.open(f"/light/{HOME_BAR}", "ask").evaluate(BOX, ["ask", ".ui-modal-panel"])
        self.assertAlmostEqual(box["middle"], HEIGHT / 2, delta=HOME_BAR)

    def test_the_page_behind_a_window_is_one_colour_while_the_keyboard_is_up(self) -> None:
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                page, sheet = self.open(f"/{theme}/{HOME_BAR}", "sheet"), ".page-dim"
                page.locator("#field").focus()
                before = page.evaluate(PAINT, sheet)
                page.evaluate("() => document.body.classList.add('kbd-up')")
                page.wait_for_timeout(300)
                during = page.evaluate(PAINT, sheet)
                focused = page.evaluate("() => document.activeElement.id")
                page.evaluate("() => document.body.classList.remove('kbd-up')")
                self.assertEqual((before["page"], during["page"]), (True, False))
                self.assertEqual((during["scroll"], during["height"], focused), (before["scroll"], before["height"], "field"))
                self.assertEqual(during["ground"], [during["dim"]] * 2)
                self.assertEqual(during["dim"][3], 255, "nothing shows through it")
                self.assertLess(during["dim"][0], max(1, before["ground"][1][0]), "as dark as the dimmed page")
                self.assertEqual(page.evaluate(PAINT, sheet), before)

    def test_the_assistant_hides_the_page_too_and_an_open_page_with_a_keyboard_stays(self) -> None:
        page = self.open(f"/light/{HOME_BAR}")
        page.evaluate("() => document.body.classList.add('kbd-up')")
        self.assertTrue(page.evaluate(PAINT, ".page-dim")["page"], "a field of the page itself")
        page.evaluate("() => document.documentElement.classList.add('asst-open')")
        page.wait_for_timeout(300)
        during = page.evaluate(PAINT, ".page-dim")
        self.assertFalse(during["page"])
        self.assertEqual(during["ground"], [during["dim"]] * 2)


if __name__ == "__main__":
    unittest.main()
