"""REAL browser E2E: choosing a file shows its name and size, × takes it back, and the actions of a notice are neutral."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-ds.css", "panel-look.css", "upload-box.css")
PAGE = """{% from "_upload_box.html" import upload_face %}{% from "macros.html" import error_flash %}
<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head><body><main class="main ds">
<form><label class="upload-box"><input type="file" name="photo" />{{ upload_face('عکس پروفایل', 'فقط JPG', 'انتخاب عکس') }}</label></form>
{{ error_flash('اتصال قطع شد. ' ~ 'آدرس پنل جواب نداد. ' * 8) }}<div class="flash warn"><span>قدیمی است</span><a class="btn btn-sm" href="#">تلاش دوباره</a></div>
</main><script src="{{ script }}"></script></body></html>"""
COLOURS = """() => [...document.querySelectorAll('.flash-more > summary > span:last-child, .flash > .btn')].map((el) => {
  const style = getComputedStyle(el), page = getComputedStyle(document.body);
  return { fill: style.backgroundColor, isPageText: style.color === page.color }; })"""


class UploadBoxTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        from app.api.app import templates

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        file = Path(folder.name) / "page.html"
        file.write_text(templates.env.from_string(PAGE).render(
            sheets=[(STATIC / name).as_uri() for name in SHEETS], script=(STATIC / "upload-box.js").as_uri()), encoding="utf-8")
        driver = sync_playwright()
        browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844})
        self.page.goto(file.as_uri())

    def choose(self, name: str, kind: str, data: bytes) -> None:
        self.page.set_input_files('input[type="file"]', {"name": name, "mimeType": kind, "buffer": data})

    def test_a_chosen_file_is_named_and_can_be_taken_back(self) -> None:
        self.choose("<b>x</b>.zip", "application/zip", b"0" * 4096)
        self.assertEqual(self.page.locator(".upload-chosen strong").inner_text(), "<b>x</b>.zip")
        self.assertEqual(self.page.locator(".upload-chosen-size").inner_text(), "۴ کیلوبایت")
        self.assertFalse(self.page.locator(".upload-face").is_visible())
        self.page.click('[aria-label="برداشتن فایل"]')
        self.assertEqual(self.page.locator(".upload-chosen").count(), 0)
        self.assertTrue(self.page.locator(".upload-face").is_visible())
        self.assertEqual(self.page.evaluate("() => document.querySelector('input').files.length"), 0)

    def test_a_second_choice_replaces_the_first_and_a_picture_is_shown(self) -> None:
        self.choose("a.pdf", "application/pdf", b"1")
        self.assertEqual(self.page.locator("img.upload-chosen-pic").count(), 0)
        self.choose("logo.png", "image/png", (STATIC / "logo-64.png").read_bytes())
        self.assertEqual(self.page.locator(".upload-chosen").count(), 1)
        self.assertEqual(self.page.locator("img.upload-chosen-pic").count(), 1)

    def test_the_actions_of_a_notice_are_white_with_the_text_colour_of_the_page(self) -> None:
        self.assertEqual(self.page.evaluate(COLOURS), [{"fill": "rgb(255, 255, 255)", "isPageText": True}] * 2)


if __name__ == "__main__":
    unittest.main()
