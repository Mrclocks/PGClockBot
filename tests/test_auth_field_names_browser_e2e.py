"""REAL browser E2E: on the pages without the panel's frame a field's name keeps the distance it has in the panel."""

from __future__ import annotations

import mimetypes
import unittest
from pathlib import Path
from typing import Any

from tests.test_auth_pages_design import render
from tests.test_delete_reason_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
PAGES = ("login.html", "login_code.html", "setup.html", "setup_restore.html")
# The same field as the settings pages draw it, measured beside each page's own.
PANEL_FIELD = '<div class="ds"><div class="setting-item"><label id="panel">نام<input /></label></div></div>'
ROOMS = """(field) => {
  // The setup shows one step at a time; every step is measured.
  document.querySelectorAll('.setup-step').forEach((step) => { step.hidden = false; });
  document.body.insertAdjacentHTML('beforeend', field);
  const boxOf = (label) => label.querySelector('input:not([type=hidden]), .ui-select, select, textarea');
  const room = (label) => {
    const box = boxOf(label), range = document.createRange();
    const words = [...label.childNodes].filter((node) => node.textContent.trim() && !node.contains(box)
      && !(node.matches && node.matches('small, [hidden]')))[0];
    range.selectNodeContents(words);
    return box.getBoundingClientRect().top - range.getBoundingClientRect().bottom;
  };
  const own = [...document.querySelectorAll('.auth-form label:not(.ui-switch-row, .upload-box)')].filter((label) => label.offsetHeight && boxOf(label));
  return { panel: room(document.getElementById('panel')), own: own.map(room) };
}"""


def _static(route: Any) -> None:
    path = STATIC / route.request.url.split("/static/", 1)[1].split("?", 1)[0]
    if not path.is_file():
        route.fulfill(status=404)
        return
    route.fulfill(body=path.read_bytes(), content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")


class AuthFieldNameTests(unittest.TestCase):
    def test_a_name_is_as_far_from_its_box_as_in_the_panel(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.route("**/static/**", _static)
                page.route("**/page/*", lambda route: route.fulfill(body=render(route.request.url.rsplit("/", 1)[1]), content_type="text/html"))
                for name in PAGES:
                    page.goto(f"http://panel.test/page/{name}")
                    rooms = page.evaluate(ROOMS, PANEL_FIELD)
                    with self.subTest(page=name):
                        self.assertGreater(rooms["panel"], 5)
                        self.assertTrue(rooms["own"])
                        for room in rooms["own"]:
                            self.assertAlmostEqual(room, rooms["panel"], delta=0.6)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
