"""REAL browser E2E: what a card draws stands 16 from its sides (DESIGN_SYSTEM.md §1), measured on the letters and the
strokes themselves; and where the parts of a small screen stand when there is little room."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

WEB = Path(__file__).resolve().parents[1] / "app" / "web"
SHEETS = ("fonts.css", "panel.css", "panel-nav-modes.css", "panel-ds.css", "panel-look.css", "panel-rows.css")
PAGE = """{% from "_ds.html" import ds_switch, ds_sec %}{% from "macros.html" import error_flash %}{% from "_icons.html" import icon, icon_tile %}
<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head>
<body><main class="main"><div class="main-body"><div class="ds ds-settings">
<div class="hub-list" id="hub"><a class="hub-row" href="#" data-row><span class="hub-text"><span class="hub-label">کیف پول</span>
<span class="hub-desc">شارژ و برداشت</span></span><span class="hub-chev">{{ icon('chev') }}</span></a></div>
<div class="card card-flush"><div class="table-wrap" id="list"><table class="table-compact table-list-sm li-tap"><tbody><tr data-row>
<td class="li-title"><button class="cell-name-text cell-name-link" type="button">سارا احمدی</button></td><td class="li-sub"><span>۲ سرویس</span></td>
<td class="li-value">۱۲ روز</td><td class="li-go"><svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6"/></svg></td></tr></tbody></table></div></div>
{% call ds_sec('گروه') %}<div class="ds-rows" id="switch"><div data-row>{{ ds_switch('one', 'یادآوری تمدید', 'سه روز قبل') }}</div></div>{% endcall %}
<div class="card-group" id="facts"><div class="card-rows"><div class="card-row" data-row><span class="card-row-name">کیف پول</span><span class="card-row-value">۵۰</span></div></div></div>
</div></div></main><script src="{{ facts }}"></script></body></html>"""
INK = """() => [...document.querySelectorAll('[data-row]')].map((row) => {
  const card = row.closest('.hub-list, .table-wrap, .ds-card, .card-group').getBoundingClientRect();
  const boxes = [];
  const words = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
  while (words.nextNode()) {
    const node = words.currentNode;
    if (!node.data.trim() || !node.parentElement.checkVisibility()) continue;
    const range = document.createRange(); range.selectNodeContents(node); boxes.push(...range.getClientRects());
  }
  row.querySelectorAll('svg path, .ui-switch-track').forEach((el) => boxes.push(el.getBoundingClientRect()));
  const seen = boxes.filter((box) => box.width > 0.5 || box.height > 0.5);
  return { kind: row.closest('[id]').id, right: card.right - Math.max(...seen.map((b) => b.right)), left: Math.min(...seen.map((b) => b.left)) - card.left };
})"""


def _document(body: str, **values: object) -> str:
    from app.api.app import templates

    return templates.env.from_string(body).render(
        sheets=[(WEB / "static" / name).as_uri() for name in SHEETS], facts=(WEB / "static" / "fact-icons.js").as_uri(), **values)


class RowSpacingTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "page.html"
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)

    def open(self, body: str, width: int):
        self.file.write_text(_document(body), encoding="utf-8")
        page = self.browser.new_page(viewport={"width": width, "height": 844})
        page.goto(self.file.as_uri())
        return page

    def test_every_kind_of_row_draws_sixteen_from_both_sides(self) -> None:
        for width in (320, 390, 1280):
            rows = self.open(PAGE, width).evaluate(INK)
            self.assertEqual({row["kind"] for row in rows}, {"hub", "list", "switch", "facts"})
            for row in rows:
                with self.subTest(width=width, kind=row["kind"]):
                    self.assertAlmostEqual(row["right"], 16, delta=2.1)
                    self.assertAlmostEqual(row["left"], 16, delta=2.1)

    def test_two_actions_stand_under_each_other_when_their_labels_do_not_fit(self) -> None:
        body = PAGE.split("<body>", 1)[0] + """<body><div class="card-buttons"><form><button class="btn">ادامه تحویل</button></form>
          <form><button class="btn btn-ghost">تحویل دستی انجام شد و تمام</button></form></div></body></html>"""
        look = """() => [...document.querySelectorAll('.card-buttons .btn')].map((el) => { const box = el.getBoundingClientRect();
          return { top: box.top, width: box.width, cut: el.scrollWidth > el.clientWidth }; })"""
        narrow, wide = (self.open(body, width).evaluate(look) for width in (300, 800))
        self.assertGreater(narrow[1]["top"], narrow[0]["top"])
        self.assertEqual(wide[1]["top"], wide[0]["top"])
        self.assertAlmostEqual(wide[0]["width"], wide[1]["width"], delta=1)
        self.assertFalse(any(button["cut"] for button in narrow + wide))

    def test_an_error_stands_under_the_title_of_its_page_on_desktop(self) -> None:
        body = PAGE.split("<body>", 1)[0] + """<body><main class="main"><div class="main-body">{{ error_flash('ذخیره نشد.') }}
          <div class="page-head"><h1>مشتری‌ها</h1></div><div class="card">…</div></div></main></body></html>"""
        for width in (1280, 1600):
            with self.subTest(width=width):
                error, title, card = self.open(body, width).evaluate(
                    "() => ['.flash', '.page-head', '.card'].map((name) => document.querySelector(name).getBoundingClientRect().top)")
                self.assertLess(title, error)
                self.assertLess(error, card)

    def test_a_short_window_keeps_a_floor_and_a_yes_or_no_question_does_not(self) -> None:
        body = PAGE.split("<body>", 1)[0] + """<body>
          <div class="ui-modal ds open" id="short"><div class="ui-modal-panel"><p>یک ردیف</p></div></div>
          <div class="ui-modal ds ds-dialog open" id="question"><div class="ui-modal-panel"><p>حذف شود؟</p></div></div></body></html>"""
        # The layout height: the box still slides in, and its drawn one is off by a hair on the way.
        heights = self.open(body, 390).evaluate(
            "() => ['short', 'question'].map((id) => document.querySelector(`#${id} .ui-modal-panel`).offsetHeight)")
        self.assertGreaterEqual(heights[0], 280)
        self.assertLess(heights[1], 280)


if __name__ == "__main__":
    unittest.main()
