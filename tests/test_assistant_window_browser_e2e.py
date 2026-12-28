"""The assistant's window in Chromium: its place above the keyboard, its suggestions, and sending again."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from app.api.app import templates
from app.services.assistant_suggestions import RECEIPTS, TODAY, Suggestion
from tests.test_ui_polish_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
STYLES = ("panel.css", "panel-ds.css", "panel-nav-modes.css", "panel-look.css", "assistant-button.css", "assistant.css")
PAGE = '<!DOCTYPE html><html lang="fa" dir="rtl" data-theme="light"><body><button class="asst-btn">x</button></body></html>'
ANSWER = {"html": '<div class="asst-msg asst-ai"><p>پاسخ</p></div>', "chat_key": "ab" * 8,
          "suggestions": [{"label": "بعدی", "text": "بعدی"}]}


class AssistantWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright

        cls.playwright = sync_playwright().start()
        cls.browser = _launch(cls.playwright)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self) -> None:
        self.page = self.browser.new_page(viewport={"width": 390, "height": 760}, reduced_motion="reduce")
        self.addCleanup(self.page.close)
        self.page.route("**/*", self.serve)
        self.replies: list[dict | None] = []
        self.asked: list[str] = []
        self.page.goto("http://panel.test/")
        for name in STYLES:
            self.page.add_style_tag(content=(STATIC / name).read_text(encoding="utf-8-sig"))
        self.page.add_script_tag(content=(STATIC / "assistant.js").read_text(encoding="utf-8"))
        window = templates.env.get_template("_assistant_window.html").render(
            model="Claude", lines=[], chat_key="", suggestions=[], customer_name="", needs_setup=False,
            starters=[Suggestion(TODAY, TODAY), Suggestion(RECEIPTS, RECEIPTS, 3)], starter_icons={TODAY: "sales", RECEIPTS: "receipt"},
        )
        self.page.evaluate(
            "(html) => panelAssistant.mount({ button: document.querySelector('.asst-btn'), html, customer: 0, section: '' })", window
        )

    def serve(self, route) -> None:
        if not route.request.url.endswith("/assistant/ask"):
            route.fulfill(body=PAGE, content_type="text/html; charset=utf-8")
            return
        self.asked.append(route.request.post_data_json["text"])
        reply = self.replies.pop(0)
        if reply is None:
            route.abort()
        else:
            route.fulfill(body=json.dumps(reply), content_type="application/json")

    def test_a_start_card_asks_and_the_next_suggestions_fold_while_typing(self) -> None:
        chip = self.page.locator(".asst-chip")
        self.replies = [ANSWER]
        self.page.locator(".asst-start .asst-card", has_text=RECEIPTS).click()
        chip.wait_for()
        self.assertEqual(self.asked, [RECEIPTS])
        self.assertFalse(self.page.locator(".asst-start").is_visible())
        gap = self.page.evaluate("""() => document.querySelector('.asst-ask').getBoundingClientRect().top
            - document.querySelector('.asst-chip').getBoundingClientRect().bottom""")
        self.assertGreaterEqual(gap, 12)
        self.assertGreaterEqual(chip.bounding_box()["height"], 34)
        self.page.locator("[data-assistant-input]").fill("فر")
        self.assertFalse(chip.is_visible())
        self.page.locator("[data-assistant-input]").fill("")
        self.assertTrue(chip.is_visible())

    def test_the_welcome_is_shown_from_its_first_line(self) -> None:
        self.page.set_viewport_size({"width": 390, "height": 360})
        shown = self.page.evaluate("""() => {
          const button = document.querySelector('.asst-btn'); button.click(); button.click();
          const log = document.querySelector('[data-assistant-log]');
          return { scrolls: log.scrollHeight > log.clientHeight, top: log.scrollTop }; }""")
        self.assertEqual(shown, {"scrolls": True, "top": 0})

    def test_the_chat_slides_under_a_glass_head_and_a_question_stops_below_it(self) -> None:
        self.replies = [{**ANSWER, "html": '<div class="asst-msg asst-ai"><p>' + "پاسخ بلند<br>" * 60 + "</p></div>"}]
        look = self.page.evaluate("""() => {
          const head = document.querySelector('.asst-head'), log = document.querySelector('.asst-log');
          const first = [...log.querySelectorAll('.asst-hello > p')][0];
          return { under: log.getBoundingClientRect().top <= head.getBoundingClientRect().top,
                   clear: first.getBoundingClientRect().top >= head.getBoundingClientRect().bottom,
                   height: head.getBoundingClientRect().height, blur: getComputedStyle(head, '::before').backdropFilter }; }""")
        self.assertEqual((look["under"], look["clear"], look["height"]), (True, True, 70))
        self.assertIn("blur(", look["blur"])
        box = self.page.locator("[data-assistant-input]")
        box.fill("سوال")
        box.press("Enter")
        self.page.locator(".asst-ai", has_text="پاسخ بلند").wait_for()
        gap = self.page.evaluate("""() => document.querySelector('.asst-me').getBoundingClientRect().top
            - document.querySelector('.asst-head').getBoundingClientRect().bottom""")
        self.assertGreaterEqual(gap, 0)
        self.assertLess(gap, 40)

    def test_the_open_window_covers_the_header_of_the_page(self) -> None:
        shown = self.page.evaluate("""() => {
          const head = document.createElement('header');
          head.className = 'page-head'; head.dataset.pageHead = 'capsule';
          head.innerHTML = '<div class="page-head-main"><h1>خانه</h1></div>';
          document.body.prepend(head);
          const win = document.querySelector('.asst-win').getBoundingClientRect();
          const z = (el) => Number(getComputedStyle(el).zIndex) || 0;
          return { top: win.top, overHeader: z(document.querySelector('.asst-dim')) > z(head) && z(head) > 0 }; }""")
        self.assertTrue(shown["overHeader"])
        self.assertLessEqual(shown["top"], 24)

    def test_a_lost_answer_is_asked_again_with_one_tap_and_keeps_what_is_being_written(self) -> None:
        self.replies = [None, ANSWER]
        box = self.page.locator("[data-assistant-input]")
        box.fill("سلام")
        box.press("Enter")
        again = self.page.get_by_role("button", name="دوباره")
        again.wait_for()
        box.fill("پیام بعدی")
        again.click()
        self.page.locator(".asst-ai", has_text="پاسخ").wait_for()
        self.assertEqual(self.asked, ["سلام", "سلام"])
        self.assertEqual((self.page.locator(".asst-me").count(), self.page.locator(".asst-problem").count()), (1, 0))
        self.assertEqual(box.input_value(), "پیام بعدی")

    def test_above_the_keyboard_the_whole_window_is_in_sight(self) -> None:
        # What iOS reports: 300 of the page is seen, and it was pushed 200 up to show the field.
        seen = {"top": 200, "height": 300}
        self.page.evaluate("""(seen) => {
            document.body.classList.add('kbd-up');
            for (const [name, value] of [['height', seen.height], ['offsetTop', seen.top]]) {
              Object.defineProperty(visualViewport, name, { value, configurable: true });
            }
            visualViewport.dispatchEvent(new Event('scroll'));
        }""", seen)
        box = self.page.locator(".asst-win").bounding_box()
        head = self.page.locator(".asst-head").bounding_box()
        self.assertGreaterEqual(head["y"], seen["top"])
        self.assertLessEqual(box["y"] + box["height"], seen["top"] + seen["height"])
        self.assertGreater(self.page.locator(".asst-log").bounding_box()["height"], 60)


if __name__ == "__main__":
    unittest.main()
