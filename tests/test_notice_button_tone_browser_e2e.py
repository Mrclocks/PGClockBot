"""REAL browser E2E: a button looks the same inside a notice as anywhere else (DESIGN_SYSTEM.md, هشدارها).

A notice is a card whose icon alone carries the severity. Its buttons used to take the notice's colour, so the same
action was yellow in one place and brand-coloured in another; now a main, neutral or red button is one colour everywhere,
with any brand colour.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-ds.css", "panel-look.css")
PAGE = """<!doctype html><html lang="fa" dir="rtl" data-theme="{theme}"{brand}><head><meta charset="utf-8" />{links}</head>
<body><main class="main ds" id="main">
<div class="flash warn" id="warn"><a class="btn btn-sm" id="warn-btn" href="#">مشاهده</a>
  <a class="btn btn-sm btn-ok" id="warn-ok" href="#">آپدیت</a><button class="btn btn-sm btn-warn" id="warn-warn">هشدار</button>
  <button class="btn btn-sm btn-danger" id="warn-danger">حذف</button><button class="btn btn-sm btn-ghost" id="warn-ghost">بستن</button></div>
<div class="flash err" id="err"><a class="btn btn-sm" id="err-btn" href="#">تنظیم</a></div>
<div class="flash ok" id="ok"><a class="btn btn-sm" id="ok-btn" href="#">ادامه</a></div>
<a class="btn" id="plain" href="#">ذخیره</a><button class="btn btn-danger" id="plain-danger">حذف</button>
<button class="btn btn-ghost" id="plain-ghost">بستن</button><a class="btn btn-ok" id="plain-ok" href="#">تأیید</a>
</main></body></html>"""

PROBE = """() => {
  const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgb = (c) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = c; ctx.fillRect(0, 0, 1, 1);
    return Array.from(ctx.getImageData(0, 0, 1, 1).data.slice(0, 3)).join(','); };
  const out = {};
  document.querySelectorAll('[id]').forEach((el) => {
    const cs = getComputedStyle(el);
    out[el.id] = { text: rgb(cs.color), fill: cs.backgroundColor };
  });
  const main = document.createElement('i');
  main.style.color = 'var(--btn-main)';
  document.body.append(main);
  out.main = getComputedStyle(main).color;
  return out;
}"""


class NoticeButtonToneTests(unittest.TestCase):
    def _colours(self, theme: str, brand: str = "") -> dict[str, dict[str, str]]:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        links = "".join(f'<link rel="stylesheet" href="{(STATIC / name).as_uri()}" />' for name in SHEETS)
        brand_attr = f' data-brand="{brand}"' if brand else ""
        with tempfile.TemporaryDirectory() as tmp:
            page_file = Path(tmp) / "page.html"
            page_file.write_text(PAGE.format(theme=theme, brand=brand_attr, links=links), encoding="utf-8")
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page()
                    page.goto(page_file.as_uri())
                    return page.evaluate(PROBE)
                finally:
                    browser.close()

    def test_every_button_keeps_its_colour_inside_every_notice(self) -> None:
        pairs = {"warn-btn": "plain", "warn-ok": "plain-ok", "warn-danger": "plain-danger", "warn-ghost": "plain-ghost",
                 "err-btn": "plain", "ok-btn": "plain"}
        for theme, brand in (("dark", ""), ("light", ""), ("dark", "purple")):
            colours = self._colours(theme, brand)
            for inside, outside in pairs.items():
                with self.subTest(theme=theme, brand=brand, button=inside):
                    self.assertEqual(colours[inside], colours[outside])

    def test_the_main_button_wears_the_brand_and_the_red_one_does_not(self) -> None:
        for theme, brand in (("dark", ""), ("light", ""), ("dark", "purple")):
            with self.subTest(theme=theme, brand=brand):
                colours = self._colours(theme, brand)
                self.assertEqual(colours["plain"]["fill"], colours["main"])
                self.assertNotEqual(colours["plain-danger"]["fill"], colours["main"])

    def test_the_three_notices_share_one_box(self) -> None:
        colours = self._colours("light")
        self.assertEqual(colours["warn"], colours["err"])
        self.assertEqual(colours["warn"], colours["ok"])


if __name__ == "__main__":
    unittest.main()
