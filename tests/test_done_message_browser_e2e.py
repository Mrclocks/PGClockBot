"""REAL browser E2E: «it is done» is one glass capsule whatever answered, a refusal is solid (DESIGN_SYSTEM.md §4, §6-3);
and the risk tag is saved by its tap, in every place that writes it."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-nav-modes.css", "panel-ds.css", "panel-look.css", "panel-rows.css", "toast.css")
PAGE = """{% from "macros.html" import person_tag, person_tag_line %}<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head>
<meta charset="utf-8" /><meta name="viewport" content="width=device-width" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head><body class="ds"><div class="main-body">
<table><tr id="mine"><td><button data-modal-load="/users/7/card?fragment=1"></button>{{ person_tag(marks) }}</td></tr>
<tr id="other"><td><button data-modal-load="/users/77/card?fragment=1"></button>{{ person_tag(marks) }}</td></tr></table></div>
<div class="ui-modal ds" id="card" hidden data-window-card><button data-modal-load="/users/7/edit"></button>{{ person_tag_line(marks) }}</div>
<div class="ui-modal ds open" data-window-card id="edit"><button id="close" data-modal-close></button></div>
<template id="late"><form method="post" action="/users/7/color-tag" data-autosave="tap" data-saves-itself data-color-tag-form data-person="7">
<input type="hidden" name="csrf_token" value="x" />{% include "_color_tag_picker.html" %}</form></template>
{% for script in scripts %}<script src="{{ script }}"></script>{% endfor %}</body></html>"""
LOOK = """(selector) => { const box = document.querySelector(selector), style = getComputedStyle(box), ico = box.querySelector('.flash-ico');
  const seen = ico && ico.getBoundingClientRect();
  return { height: box.offsetHeight, radius: style.borderTopLeftRadius, glass: style.backdropFilter !== 'none', back: style.backgroundColor,
    tick: seen ? [seen.width, seen.height] : null }; }"""


class DoneMessageTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        from app.api.app import templates
        from app.services.color_tags import color_tags_for_ui
        from app.services.customer_row import Mark

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        file = Path(folder.name) / "page.html"
        file.write_text(templates.env.from_string(PAGE).render(
            sheets=[(STATIC / name).as_uri() for name in SHEETS], marks=[Mark("مطمئن", "ok", "risk")],
            scripts=[(STATIC / name).as_uri() for name in ("flash-icons.js", "settings-autosave.js", "edit-window.js", "modal-unsaved.js")],
            color_tags=color_tags_for_ui(), selected_color="green"), encoding="utf-8")
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(viewport={"width": 390, "height": 800}, reduced_motion="reduce")
        self.page.goto(file.as_uri())
        self.page.evaluate("""() => { window.sent = []; window.answer = 'ok=1'; window.asked = 0;
          window.panelConfirm = () => { window.asked += 1; return new Promise(() => {}); };
          window.fetch = async (url, options) => { window.sent.push(options.body.get('color_tag'));
            return { url: 'http://panel.invalid/users?' + window.answer, ok: true, status: 200, text: async () => '<div class="main-body"></div>' }; };
          const window7 = document.getElementById('edit'); window7.append(document.getElementById('late').content.cloneNode(true));
          document.dispatchEvent(new CustomEvent('panel:dom-ready', { detail: { root: window7 } })); }""")

    def tags(self) -> dict[str, str]:
        return self.page.evaluate("() => Object.fromEntries(['mine', 'other', 'card'].map((id) => [id, document.querySelector(`#${id} [data-tag=risk]`).textContent.trim()]))")

    def pick(self, key: str) -> None:
        self.page.locator(f"#edit input[value={key}]").click()
        self.page.wait_for_selector(".save-toast")

    def test_every_done_message_is_the_same_glass_capsule(self) -> None:
        self.page.evaluate("""() => document.querySelector('.main-body').insertAdjacentHTML('afterbegin',
          '<div class="flash ok" id="form"><span>سرویس تمدید شد<bdi class="toast-sub">svc_1</bdi></span></div>')""")
        self.page.wait_for_selector("#form .flash-ico")
        self.pick("red")
        answer, saved = self.page.evaluate(LOOK, "#form"), self.page.evaluate(LOOK, ".save-toast")
        self.assertGreaterEqual(answer.pop("height"), saved["height"])
        self.assertEqual(saved.pop("height"), 54)
        self.assertEqual(answer, saved)
        self.assertEqual((saved["glass"], saved["tick"], saved["radius"]), (True, [28, 28], "27px"))

    def test_a_refusal_is_solid_and_so_is_every_message_on_a_weak_phone(self) -> None:
        self.page.evaluate("() => { window.answer = 'err=1'; }")
        self.pick("red")
        refused = self.page.evaluate(LOOK, ".save-toast")
        self.assertEqual((refused["glass"], refused["back"], refused["tick"]), (False, "rgb(255, 255, 255)", None))
        self.page.evaluate("() => { window.answer = 'ok=1'; document.documentElement.classList.add('lite'); document.querySelector('.save-toast').remove(); }")
        self.pick("orange")
        plain = self.page.evaluate(LOOK, ".save-toast")
        self.assertEqual((plain["glass"], plain["back"]), (False, "rgb(253, 253, 254)"))

    def test_the_risk_tag_is_saved_by_its_tap_and_changed_wherever_that_person_is_written(self) -> None:
        self.pick("red")
        self.assertEqual((self.page.evaluate("window.sent"), self.tags()), (["red"], {"mine": "ریسک بالا", "other": "مطمئن", "card": "ریسک بالا"}))
        self.assertIn("person-tag--danger", self.page.locator("#mine [data-tag=risk]").get_attribute("class") or "")
        self.page.locator(".save-toast button").click()
        self.page.wait_for_function("() => window.sent.length === 2")
        self.page.wait_for_function("() => document.querySelector('#mine [data-tag=risk]').textContent.trim() === 'مطمئن'")
        self.assertEqual((self.page.evaluate("window.sent"), self.page.locator("#edit input:checked").get_attribute("value")), (["red", "green"], "green"))

    def test_a_window_whose_tag_was_saved_closes_without_asking(self) -> None:
        self.pick("red")
        self.page.locator("#close").dispatch_event("click")
        self.assertEqual(self.page.evaluate("window.asked"), 0)

    def test_a_refused_tag_goes_back_and_no_name_is_changed(self) -> None:
        self.page.evaluate("() => { window.answer = 'err=1'; }")
        self.pick("red")
        self.assertEqual((self.page.locator("#edit input:checked").get_attribute("value"), self.tags()["mine"]), ("green", "مطمئن"))


if __name__ == "__main__":
    unittest.main()
