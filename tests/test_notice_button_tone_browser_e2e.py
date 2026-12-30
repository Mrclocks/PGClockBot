"""REAL browser E2E: every button inside a notice is the same neutral capsule (DESIGN_SYSTEM.md §6-3).

A notice is a tinted box whose tint and icon carry the severity. A brand-coloured, green or yellow button on that tint
fought with it, so whatever the button does it is one plain capsule there, with any brand colour; only a red action
keeps its red words.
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

    def test_every_button_is_one_neutral_capsule_inside_every_notice(self) -> None:
        for theme, brand in (("dark", ""), ("light", ""), ("dark", "purple")):
            colours = self._colours(theme, brand)
            capsule = colours["warn-btn"]
            self.assertEqual(capsule["text"], "247,247,250" if theme == "dark" else "22,23,27")
            self.assertNotIn(capsule["fill"], (colours["main"], colours["warn"]["fill"]))
            for button in ("warn-ok", "warn-warn", "warn-ghost", "err-btn", "ok-btn"):
                with self.subTest(theme=theme, brand=brand, button=button):
                    self.assertEqual(colours[button], capsule)
            with self.subTest(theme=theme, brand=brand, button="warn-danger"):
                self.assertNotEqual(colours["warn-danger"]["text"], capsule["text"])

    def test_the_main_button_wears_the_brand_and_the_red_one_does_not(self) -> None:
        for theme, brand in (("dark", ""), ("light", ""), ("dark", "purple")):
            with self.subTest(theme=theme, brand=brand):
                colours = self._colours(theme, brand)
                self.assertEqual(colours["plain"]["fill"], colours["main"])
                self.assertNotEqual(colours["plain-danger"]["fill"], colours["main"])

    def test_each_severity_has_its_own_tint_and_the_same_text_colour(self) -> None:
        for theme in ("light", "dark"):
            colours = self._colours(theme)
            with self.subTest(theme=theme):
                self.assertEqual(len({colours[kind]["fill"] for kind in ("warn", "err", "ok")}), 3)
                self.assertEqual(len({colours[kind]["text"] for kind in ("warn", "err", "ok")}), 1)


if __name__ == "__main__":
    unittest.main()
