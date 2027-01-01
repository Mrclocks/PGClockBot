"""REAL browser E2E: a running job shows one bar that fills, and a message preview looks like Telegram."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
SHEETS = ("panel.css", "panel-ds.css", "panel-look.css", "progress.css")
PAGE = """{% from "_progress.html" import run_card, restart_progress %}{% from "_message_buttons.html" import message_preview %}
<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head><body><main class="main ds">
{{ run_card('repair', 'نصب دوباره', 40, meta='نسخهٔ فعلی', steps=[(0, 30), (30, 80), (80, 100)]) }}
<div class="restart">{{ restart_progress('unused') }}</div>
<textarea id="text">سلام</textarea><div class="ds-card ds-card-flush">{{ message_preview('#text') }}</div>
<div class="ds-card"><div class="msg-btns"><div class="msg-btns-rows"></div><button type="button" class="ds-add">افزودن</button></div></div>
</main></body></html>"""


class RunCardTests(unittest.TestCase):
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
            sheets=[(STATIC / name).as_uri() for name in SHEETS]), encoding="utf-8")
        driver = sync_playwright()
        browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
        self.page.goto(file.as_uri())
        for script in ("fa-number.js", "progress-bar.js"):
            self.page.add_script_tag(path=str(STATIC / script))

    def style(self, selector: str, name: str) -> str:
        return self.page.evaluate("([s, n]) => getComputedStyle(document.querySelector(s))[n]", [selector, name])

    def drawn(self, percent: int, tone: str) -> dict:
        """The card after its script was told ``percent``: what it says and how much of each piece is filled."""
        return self.page.evaluate("""async ([percent, tone]) => {
          const card = document.querySelector('[data-repair-hero]');
          PanelProgress.showCard(card, { percent, tone, label: 'x' });
          const filled = (el) => { const cut = getComputedStyle(el, '::before').clipPath.match(/([\\d.]+)%/); return 100 - Math.round(Number(cut ? cut[1] : 0)); };
          const pieces = [...card.querySelectorAll('.share-bar > i')];
          return { height: card.querySelector('.share-bar').offsetHeight, percent: card.querySelector('[data-run-percent]').textContent,
            word: card.querySelector('[data-run-state]').textContent, states: pieces.map((el) => el.dataset.state), filled: pieces.map(filled),
            stop: getComputedStyle(pieces[1], '::before').backgroundColor, first: getComputedStyle(pieces[0], '::before').backgroundColor };
        }""", [percent, tone])

    def test_the_bar_of_a_job_has_a_piece_for_each_stage(self) -> None:
        got = self.drawn(55, "")
        self.assertEqual((got["height"], got["percent"], got["word"]), (12, "۵۵٪", "در حال انجام"))
        self.assertEqual(got["states"], ["done", "now", "next"])
        self.assertEqual(got["stop"], got["first"])

    def test_a_job_that_stopped_keeps_its_percent_and_turns_that_piece_red(self) -> None:
        self.drawn(55, "")
        got = self.drawn(55, "err")
        self.assertEqual((got["percent"], got["word"], got["states"]), ("۵۵٪", "متوقف شد", ["done", "stop", "next"]))
        self.assertNotEqual(got["stop"], got["first"])
        self.assertEqual(self.drawn(100, "ok")["states"], ["done", "done", "done"])

    def test_the_restart_note_has_the_same_bar(self) -> None:
        bar = self.page.evaluate("""() => {
          document.querySelectorAll('.restart [hidden]').forEach((el) => { el.hidden = false; });
          const bar = document.querySelector('.restart [role="progressbar"]');
          PanelProgress.show(bar, { percent: 50, tone: '' });
          return [bar.offsetHeight, [...bar.children].map((el) => el.dataset.state)]; }""")
        self.assertEqual(bar, [12, ["done", "now"]])

    def test_a_coloured_key_is_solid_with_white_words_and_no_line_hangs_over_the_add_button(self) -> None:
        self.page.evaluate("""() => { const row = document.querySelector('.tg-keys');
          row.innerHTML = '<div class="tg-key-row"><span class="tg-key" data-tone="danger">x</span></div>'; }""")
        self.assertEqual(self.style(".tg-key", "color"), "rgb(255, 255, 255)")
        widths = [self.page.locator(name).bounding_box()["width"] for name in (".tg-bubble", ".tg-keys")]
        self.assertEqual(widths[0], widths[1])
        self.assertEqual(self.style(".ds-add", "borderTopWidth"), "0px")
        self.assertNotEqual(self.style(".ds-add", "backgroundColor"), "rgba(0, 0, 0, 0)")


if __name__ == "__main__":
    unittest.main()
