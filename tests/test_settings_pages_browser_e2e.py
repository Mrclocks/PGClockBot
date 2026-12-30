"""REAL browser E2E: settings are the same at every width: one list of rows, and one page per row with a way back.

The list is a single column of rows of one height on a phone and on a desktop; a page keeps its back button at every
width, and its blocks stand 20 apart (DESIGN_SYSTEM.md §1).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-ds.css", "panel-nav-modes.css", "panel-ds.css", "panel-look.css")
HEAD = """<!doctype html><html lang="fa" dir="rtl" data-theme="dark"><head><meta charset="utf-8" />{links}</head>
<body><main class="main" id="main"><div class="main-body">{body}</div></main></body></html>"""
PAGE = """<div class="ds ds-settings">
<div class="page-head page-head--detail" data-page-head="flow"><div class="page-head-main">
  <a class="page-back" id="back" href="/settings" aria-label="بازگشت">‹</a><h1>هویت ربات</h1></div></div>
<nav class="section-tabs settings-tabs settings-sections" id="tabs"><a class="active" href="#">خوش‌آمد</a><a href="#">پروفایل</a></nav>
<div class="settings-layout" id="block"><div class="settings-main"><div class="card">فرم</div></div></div>
</div>"""
LIST = """<div class="ds ds-settings"><div class="page-head" data-page-head="flow"><h1>تنظیمات ربات</h1></div>
<section class="hub-group"><h2 class="hub-group-title">ظاهر ربات</h2><div class="hub-list" id="list">{rows}</div></section></div>"""
ROW = """<a class="hub-row" href="#"><span class="hub-ico"></span><span class="hub-text"><span class="hub-label">صفحه {n}</span>
<span class="hub-desc">{desc}</span></span><span class="hub-chev"></span></a>"""

LAYOUT = """() => {
  const box = (id) => document.getElementById(id).getBoundingClientRect();
  return { back: getComputedStyle(document.getElementById('back')).display !== 'none',
    blockGap: Math.round(box('block').top - box('tabs').bottom) };
}"""
ROWS = """() => {
  const rows = [...document.getElementById('list').children].map((t) => t.getBoundingClientRect());
  return { starts: [...new Set(rows.map((t) => Math.round(t.right)))], heights: [...new Set(rows.map((t) => Math.round(t.height)))] };
}"""
TARGET = """<div class="ds ds-settings"><div style="height:1500px"></div>
<section class="ds-sec ds-toggle-sec" id="one"><h2>تمدید</h2></section><div style="height:3000px"></div></div>"""


class SettingsPagesTests(unittest.TestCase):
    def _probe(self, body: str, width: int, script: str, *, anchor: str = "") -> dict:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        links = "".join(f'<link rel="stylesheet" href="{(STATIC / name).as_uri()}" />' for name in SHEETS)
        with tempfile.TemporaryDirectory() as tmp:
            page_file = Path(tmp) / "page.html"
            page_file.write_text(HEAD.format(links=links, body=body), encoding="utf-8")
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": width, "height": 900})
                    page.goto(page_file.as_uri() + anchor)
                    return page.evaluate(script)
                finally:
                    browser.close()

    def test_a_page_keeps_its_back_button_and_its_spacing_at_every_width(self) -> None:
        for width in (1024, 1280, 1920):
            with self.subTest(width=width):
                self.assertEqual(self._probe(PAGE, width, LAYOUT), {"back": True, "blockGap": 20})

    def test_the_list_is_one_column_of_rows_of_one_height(self) -> None:
        rows = "".join(ROW.format(n=n, desc="توضیح کوتاه") for n in range(4))
        for width in (390, 1000, 1500):
            with self.subTest(width=width):
                got = self._probe(LIST.format(rows=rows), width, ROWS)
                self.assertEqual(len(got["starts"]), 1, "every row starts on one line")
                self.assertEqual(len(got["heights"]), 1, f"every row has one height {got['heights']}")

    def test_a_link_to_one_section_stops_below_the_floating_header(self) -> None:
        for width in (390, 1280):
            with self.subTest(width=width):
                got = self._probe(TARGET, width, "() => ({ top: document.getElementById('one').getBoundingClientRect().top })", anchor="#one")
                self.assertGreater(got["top"], 54, "the header is 54 high and stands off the edge")
                self.assertLess(got["top"], 110)


if __name__ == "__main__":
    unittest.main()
