"""Size, colour and motion rules of docs/DESIGN_SYSTEM.md, measured in Chromium with the shipped stylesheets."""

from __future__ import annotations

import asyncio
import unittest

from jinja2 import Environment, FileSystemLoader

from tests.test_ui_polish_browser_e2e import WEB, _launch, _Pages

LONG = "پلن ویژهٔ سه‌ماههٔ خانوادگی با حجم دویست گیگابایت و اتصال هم‌زمان ده دستگاه برای همهٔ اعضا"
ROOTS = "".join(f'<link rel="stylesheet" href="/static/{name}">' for name in
                ("panel.css", "panel-ds.css", "panel-nav-modes.css", "panel-look.css",
                 "panel-rows.css"))


def _dismiss_button() -> str:
    env = Environment(loader=FileSystemLoader(str(WEB / "templates")), autoescape=True)
    return env.from_string(
        '{% from "macros.html" import inbox_dismiss_btn %}{{ inbox_dismiss_btn("ticket_waiting", "4") }}'
    ).render()


def _page(theme: str) -> str:
    return f"""<!doctype html><html lang="fa" dir="rtl" data-theme="{theme}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width">{ROOTS}</head><body><main class="main ds" id="main">
<div class="page-head"><p id="lead">توضیح</p></div>
<div class="card"><p class="muted" id="hint">توضیح</p><h2 id="title">عنوان</h2>
<button class="btn" id="primary">ذخیره</button><button class="btn btn-danger" id="danger">رد</button>{_dismiss_button()}
<label class="form-field">متن<textarea id="area"></textarea></label>
<label class="form-field">پلن<select id="plan"><option value="">انتخاب</option><option value="1">{LONG}</option></select></label>
</div>
<div class="card"><table class="table-list-sm" id="list"><tbody><tr>
<td class="li-title"><button type="button" class="cell-user-link" dir="auto">{LONG}</button> <span class="li-only li-id" dir="ltr">(#9103)</span></td></tr></tbody></table></div>
<div class="card-rows page-more-rows" id="grid"><form><button class="btn btn-sm">تمدید</button></form>
<form><button class="btn btn-sm btn-danger">غیرفعال‌سازی حساب</button></form>
<form><button class="btn btn-sm btn-danger">مسدود</button></form></div>
<a class="topbar-inbox" href="/inbox"><span class="topbar-inbox-count">۱</span></a>
<div id="home-dash"><section data-inbox-count="5"></section></div>
</main>
<div class="ui-modal" id="ui-confirm"><div class="ui-modal-backdrop"></div>
<div class="ui-modal-panel"><button class="btn btn-ghost" id="cancel" data-confirm-cancel>انصراف</button></div></div>
<script src="/static/menu-place.js"></script><script src="/static/panel.js"></script>
<script src="/static/fa-number.js"></script><script src="/static/inbox-badge.js"></script></body></html>"""


MEASURE = """() => {
  const paint = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgba = (c) => { paint.clearRect(0, 0, 1, 1); paint.fillStyle = c; paint.fillRect(0, 0, 1, 1);
                        return [...paint.getImageData(0, 0, 1, 1).data]; };
  const over = (top, under) => { const a = top[3] / 255; return under.map((v, i) => i < 3 ? top[i] * a + v * (1 - a) : 255); };
  const ground = (el) => el ? over(rgba(getComputedStyle(el).backgroundColor), ground(el.parentElement)) : [255, 255, 255, 255];
  const light = (c) => { const [r, g, b] = c.slice(0, 3).map((v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
                         return .2126 * r + .7152 * g + .0722 * b; };
  const contrast = (id) => { const el = document.getElementById(id), bg = ground(el), fg = over(rgba(getComputedStyle(el).color), bg);
                             const [a, b] = [light(fg), light(bg)].sort((x, y) => y - x); return (a + .05) / (b + .05); };
  const spread = (id) => { const c = ground(document.getElementById(id)); return Math.max(...c.slice(0, 3)) - Math.min(...c.slice(0, 3)); };
  document.querySelector('.ui-select-toggle').click();
  const last = [...document.querySelectorAll('.ui-select-menu.is-ported button')].pop(), option = last.firstElementChild || last;
  const name = document.querySelector('#list button'), id = document.querySelector('#list .li-id').getBoundingClientRect();
  const list = document.getElementById('list').getBoundingClientRect();
  document.dispatchEvent(new CustomEvent('panel-widgets-ready'));
  const grid = document.getElementById('grid'), edge = grid.getBoundingClientRect();
  const cards = [...grid.children].map((el) => el.getBoundingClientRect());
  return {
    outside: [...grid.querySelectorAll('.btn')].filter((b) => b.scrollWidth > b.clientWidth
      || b.getBoundingClientRect().left < edge.left - .5 || b.getBoundingClientRect().right > edge.right + .5).length,
    gridGap: Math.round(cards[1].top > cards[0].top ? cards[1].top - cards[0].bottom : cards[0].left - cards[1].right),
    bell: document.querySelector('.topbar-inbox-count').textContent,
    contrast: Object.fromEntries(['lead', 'hint', 'primary', 'danger'].map((k) => [k, contrast(k)])),
    primary: getComputedStyle(document.getElementById('primary')).backgroundColor,
    white: getComputedStyle(document.getElementById('primary')).color,
    cancelSpread: spread('cancel'), dangerSpread: spread('danger'),
    area: getComputedStyle(document.getElementById('area')).borderTopLeftRadius,
    title: getComputedStyle(document.getElementById('title')).fontWeight,
    dismiss: document.querySelector('.inbox-dismiss-btn').textContent.trim(),
    option: { cut: option.scrollWidth > option.clientWidth, dots: getComputedStyle(option).textOverflow },
    name: { cut: name.scrollWidth > name.clientWidth, dots: getComputedStyle(name).textOverflow,
            lines: Math.round(name.getBoundingClientRect().height / parseFloat(getComputedStyle(name).lineHeight)) },
    idInside: id.width > 0 && id.left >= list.left && id.right <= list.right,
  };
}"""
BACKDROP = """(closing) => {
  const modal = document.getElementById('ui-confirm');
  modal.className = closing ? 'ui-modal open is-closing' : 'ui-modal open';
  const back = modal.querySelector('.ui-modal-backdrop');
  return new Promise((done) => setTimeout(() => done({ opacity: getComputedStyle(back).opacity,
    seen: getComputedStyle(back).visibility === 'visible' && getComputedStyle(modal).visibility === 'visible' }), 400));
}"""


def _measure() -> dict:
    from playwright.sync_api import sync_playwright

    pages = _Pages({f"/{theme}": _page(theme) for theme in ("light", "dark")})
    pages.start()
    found: dict = {}
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            for theme in ("light", "dark"):
                page = browser.new_page(viewport={"width": 320, "height": 800}, reduced_motion="reduce")
                page.goto(f"http://127.0.0.1:{pages.port}/{theme}")
                page.wait_for_selector(".ui-select-toggle")
                found[theme] = page.evaluate(MEASURE)
                found[theme]["open"] = page.evaluate(BACKDROP, False)
                found[theme]["closing"] = page.evaluate(BACKDROP, True)
        finally:
            browser.close()
            pages.stop()
    return found


class UiRulesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.found = await asyncio.to_thread(_measure)

    async def test_the_rules_hold_in_both_themes(self) -> None:
        for theme, got in self.found.items():
            with self.subTest(theme=theme):
                for name, ratio in got["contrast"].items():
                    self.assertGreaterEqual(ratio, 4.5, name)
                self.assertEqual((got["primary"], got["white"]), ("rgb(0, 113, 227)", "rgb(255, 255, 255)"))
                self.assertLessEqual(got["cancelSpread"], 12, "«انصراف» is neutral grey")
                self.assertGreater(got["dangerSpread"], 12, "a dangerous button stays red")
                self.assertEqual((got["area"], got["title"]), ("22px", "700"))
                self.assertEqual(got["dismiss"], "پنهان کن")
                self.assertEqual((got["outside"], got["gridGap"]), (0, 0), "actions in a card are whole rows of one box")
                self.assertEqual(got["bell"], "۵", "the bell follows the home page's «همهٔ … مورد»")
                self.assertEqual(got["option"], {"cut": True, "dots": "ellipsis"})
                self.assertEqual(got["name"], {"cut": True, "dots": "ellipsis", "lines": 1})
                self.assertTrue(got["idInside"], "the order number is always whole")

    async def test_reduced_motion_still_dims_the_page_behind_a_window_and_closes_it(self) -> None:
        for theme, got in self.found.items():
            with self.subTest(theme=theme):
                self.assertEqual(got["open"], {"opacity": "1", "seen": True})
                self.assertFalse(got["closing"]["seen"])


if __name__ == "__main__":
    unittest.main()
