"""REAL browser E2E: the update page script drives the new version card.

Tapping a channel in the capsule switches the hidden channel select and asks the server for that channel; the
answer recolours the card (green and no install button when that channel has nothing newer) and redraws the
changelog. «همهٔ تغییرها» reveals the notes past the first five.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch
from tests.test_update_page_design import REVISION_AHEAD, _notes, render_update

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "web" / "static"
DEV_ANSWER = {
    "ok": True, "channel": "dev", "channel_label": "توسعه", "local_version": "0.9.0", "can_start_update": False,
    "update_info": {"update_available": False, "remote_version": "0.9.0", "checked": True},
    "migration_preflight": {}, "channel_check_tone": "ok",
    "changelog": {"title": "تغییرات نسخه 0.9.0", "has_notes": True, "blocks": [
        {"version": "0.9.0", "items": [{"topic": "<b>x</b>", "text": "<img src=x>", "tone": "fix", "icon": "shield"}]}]},
}
STUB = """(answer) => {
  window.__calls = [];
  window.fetch = (url, opts) => {
    window.__calls.push({ url: String(url), body: opts && opts.body });
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200 }));
  };
}"""
STATE = """() => ({
  tone: document.getElementById('upd-hero').dataset.tone,
  select: document.getElementById('upd-channel').value,
  active: [...document.querySelectorAll('#upd-channel-seg button')].filter((b) => b.classList.contains('on')
    && getComputedStyle(b).backgroundColor !== getComputedStyle(b.parentElement).backgroundColor).map((b) => b.dataset.channel).join(),
  startHidden: document.getElementById('upd-start').hidden,
  oldHidden: document.getElementById('upd-local-box').hidden,
  rows: document.querySelectorAll('.upd-note-row').length,
  hiddenRows: document.querySelectorAll('.upd-note-row[hidden]').length,
  moreHidden: document.getElementById('upd-changelog-more').hidden,
  icons: [...document.querySelectorAll('.upd-note-row > .tile')].map((tile) => tile.className).join(),
  injected: document.querySelectorAll('#upd-changelog-blocks img, #upd-changelog-blocks b').length,
  calls: window.__calls || [],
})"""


@contextmanager
def _browser() -> Iterator[tuple[object, str]]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # optional dependency in some environments
        raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        yield playwright, tmp


class UpdatePageScriptTests(unittest.TestCase):
    def _open(self, playwright, tmp: str, **state):
        page_file = Path(tmp) / "page.html"
        page_file.write_text(render_update(**(state or {"available": True, "notes": _notes(7)})).html, encoding="utf-8")
        browser = _launch(playwright)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        for sheet in ("panel.css", "panel-ds.css", "panel-look.css", "state-card.css", "progress.css", "panel-update.css"):
            # The sheet begins with a byte order mark, which would void its first rule when it is put inline.
            page.add_style_tag(content=(STATIC / sheet).read_text(encoding="utf-8-sig"))
        page.evaluate(STUB, DEV_ANSWER)
        for script in ("fa-number.js", "progress-bar.js", "panel.js"):
            page.add_script_tag(path=str(STATIC / script))
        return browser, page

    def test_tapping_a_channel_checks_it_and_recolours_the_card(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            browser, page = self._open(playwright, tmp)
            try:
                before = page.evaluate(STATE)
                self.assertEqual(before["active"], "main", "the saved channel is drawn as the chosen one")
                page.click('#upd-channel-seg button[data-channel="dev"]')
                page.wait_for_function("document.getElementById('upd-hero').dataset.tone === 'ok'")
                after = page.evaluate(STATE)
            finally:
                browser.close()
        self.assertEqual((before["tone"], before["startHidden"], before["oldHidden"]), ("brand", False, False))
        channel_calls = [c for c in after["calls"] if "/update/channel" in c["url"]]
        self.assertEqual(len(channel_calls), 1)
        self.assertEqual(json.loads(channel_calls[0]["body"])["channel"], "dev")
        self.assertEqual((after["select"], after["active"]), ("dev", "dev"))
        self.assertTrue(after["startHidden"], "nothing newer on that channel: no install button")
        self.assertTrue(after["oldHidden"], "only the installed version is shown")
        self.assertEqual(after["rows"], 1)
        self.assertIn("tile--blue", after["icons"], "a row drawn by the script has the icon of its topic")
        self.assertEqual(after["injected"], 0, "note text from the server is escaped")

    def test_a_block_by_the_database_is_told_once_and_offers_no_install(self) -> None:
        told = """() => ['upd-migration-flash', 'upd-version-flash', 'upd-start'].map((id) => document.getElementById(id).hidden)"""
        with _browser() as (playwright, tmp):
            browser, page = self._open(playwright, tmp, available=True)
            try:
                unchecked = {"update_available": False, "checked": False, "label": "بررسی نشد"}
                page.evaluate(STUB, {**DEV_ANSWER, "update_info": unchecked, "migration_preflight": REVISION_AHEAD})
                page.click('#upd-channel-seg button[data-channel="dev"]')
                page.wait_for_function("document.getElementById('upd-hero').dataset.tone === 'warn'")
                self.assertEqual(page.evaluate(told), [False, True, True])
            finally:
                browser.close()

    def test_what_is_new_stays_beside_a_running_update_on_a_desktop_only(self) -> None:
        shown = "() => document.getElementById('upd-changelog').checkVisibility()"
        with _browser() as (playwright, tmp):
            browser, page = self._open(playwright, tmp)
            try:
                page.evaluate("() => document.querySelector('.ds.upd').setAttribute('data-show-ops', '1')")
                seen = {}
                for width in (390, 1280):
                    page.set_viewport_size({"width": width, "height": 900})
                    seen[width] = page.evaluate(shown)
            finally:
                browser.close()
        self.assertEqual(seen, {390: False, 1280: True})

    def test_show_all_reveals_the_rest_of_the_notes(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            browser, page = self._open(playwright, tmp)
            try:
                before = page.evaluate(STATE)
                page.click("#upd-changelog-more")
                after = page.evaluate(STATE)
            finally:
                browser.close()
        self.assertEqual((before["rows"], before["hiddenRows"]), (7, 2))
        self.assertEqual(after["hiddenRows"], 0)
        self.assertTrue(after["moreHidden"])

    def test_the_card_keeps_one_height_in_every_state(self) -> None:
        states = {
            "waits": {"available": True}, "runs": {"available": True, "state": "running", "step_key": "deps"},
            "up to date": {"available": False}, "blocked": {"available": True, "preflight": REVISION_AHEAD},
            "failed": {"available": True, "state": "error", "message": "خطای بلند " * 60},
        }
        measure = """() => { const card = document.getElementById('upd-hero'), box = card.getBoundingClientRect();
          const inside = [...card.querySelectorAll(':scope > :not(.state-waves)')].filter((el) => el.offsetHeight);
          return [box.height, inside.every((el) => el.getBoundingClientRect().bottom <= box.bottom - 8)]; }"""
        with _browser() as (playwright, tmp):
            for width in (320, 1280):
                heights = {}
                for name, state in states.items():
                    browser, page = self._open(playwright, tmp, **state)
                    page.set_viewport_size({"width": width, "height": 800})
                    heights[name] = page.evaluate(measure)
                    browser.close()
                with self.subTest(width=width):
                    self.assertEqual(len({height for height, _fits in heights.values()}), 1, heights)
                    self.assertTrue(all(fits for _height, fits in heights.values()), heights)

    def test_the_running_percent_stands_in_the_middle_of_its_card(self) -> None:
        # The note about an unread channel is told before the install, not beside its percent.
        note = {"tone": "warn", "label": "بررسی مایگریشن کانال ناموفق", "message": "فهرست خوانده نشد"}
        room = """() => { const card = document.getElementById('upd-hero').getBoundingClientRect();
          const top = document.getElementById('upd-percent').getBoundingClientRect().top;
          return [top - card.top, card.bottom - document.getElementById('upd-stay-warn').getBoundingClientRect().bottom]; }"""
        is_told = "() => document.getElementById('upd-migration-flash').checkVisibility()"
        with _browser() as (playwright, tmp):
            for width in (320, 390, 1280):
                browser, page = self._open(playwright, tmp, available=True, preflight=note)
                try:
                    page.set_viewport_size({"width": width, "height": 800})
                    told = page.evaluate(is_told)
                    page.evaluate(STUB, {"ok": True, "state": "running", "percent": 5, "step_key": "fetch",
                                         "status": {"state": "running", "percent": 5, "step_key": "fetch"}})
                    page.click("#upd-start")
                    page.wait_for_function("document.getElementById('upd-percent').checkVisibility()")
                    above, below = page.evaluate(room)
                    with self.subTest(width=width):
                        self.assertAlmostEqual(above, below, delta=1)
                        self.assertGreaterEqual(above, 20)
                        self.assertEqual((told, page.evaluate(is_told)), (True, False))
                finally:
                    browser.close()

    def test_the_bar_never_goes_back_and_a_failure_turns_its_stage_red(self) -> None:
        bar = """() => ({ now: document.getElementById('upd-fill').getAttribute('aria-valuenow'),
          stages: [...document.querySelectorAll('#upd-stages [data-state]')].map((row) => row.dataset.state).join(),
          tone: document.getElementById('upd-hero').dataset.tone, start: document.getElementById('upd-start').textContent.trim(),
          reason: document.querySelector('#upd-version-flash [data-text]').textContent, bar: document.getElementById('upd-fill').checkVisibility(),
          pieces: [...document.getElementById('upd-fill').children].map((el) => el.dataset.state).join(), stop: document.querySelector('.upd-stop').checkVisibility() ? document.querySelector('.upd-stop').innerText : '' })"""
        with _browser() as (playwright, tmp):
            browser, page = self._open(playwright, tmp, available=True)
            def report(**status: object) -> None:
                page.evaluate(STUB, {"ok": True, "to_version": "0.9.1", **status})

            try:
                report(status={"state": "running", "percent": 35, "step_key": "fetch"}, state="running", percent=35, step_key="fetch")
                page.click("#upd-start")
                page.wait_for_function("document.getElementById('upd-fill').getAttribute('aria-valuenow') === '35'")
                fetched = page.evaluate(bar)
                report(state="running", percent=15, step_key="backup")
                page.wait_for_function("document.querySelectorAll('#upd-stages [data-state=done]').length === 1")
                backup = page.evaluate(bar)
                report(state="error", percent=15, step_key="backup", message="آپدیت ناموفق بود؛ دیسک پر است")
                page.wait_for_function("document.getElementById('upd-hero').dataset.tone === 'err'")
                failed = page.evaluate(bar)
            finally:
                browser.close()
        self.assertEqual((fetched["now"], fetched["stages"], fetched["bar"], fetched["stop"]), ("35", "now,next,next,next", True, ""))
        self.assertEqual((backup["now"], backup["stages"]), ("35", "done,now,next,next"))
        self.assertEqual((failed["start"], failed["reason"], failed["now"], failed["bar"]), ("تلاش دوباره", "دیسک پر است", "35", True))
        self.assertEqual((failed["pieces"], failed["stop"]), ("done,stop,next,next", "در «بکاپ» متوقف شد"))


if __name__ == "__main__":
    unittest.main()
