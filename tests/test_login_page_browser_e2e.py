"""The sign-in page in Chromium: nothing is cut at its edges, and nothing moves or hides when a phone opens its keyboard."""

from __future__ import annotations

import asyncio

from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import RoutesHarness

PHONE = {"width": 440, "height": 956}
# What the keyboard of this phone leaves of the screen, with its row of saved passwords.
ABOVE_KEYBOARD = 556
EDGES = """({ height: document.querySelector('.auth-wrap').getBoundingClientRect().height, scrolls: document.documentElement.scrollHeight - innerHeight })"""
MOVES = """document.getAnimations().flatMap((one) => one.effect.getKeyframes()).some((frame) => 'transform' in frame || 'translate' in frame)"""
FIELD = "(id) => { const s = getComputedStyle(document.getElementById(id)); return [s.boxShadow, s.webkitTextFillColor]; }"


def _look(html: str) -> dict:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/login": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(viewport=PHONE, color_scheme="dark")
            page.goto(f"http://127.0.0.1:{server.port}/login", wait_until="commit")
            page.wait_for_selector("#login-submit")
            found = {"moves": page.evaluate(MOVES), "edges": page.evaluate(EDGES)}
            found["button"] = page.evaluate("document.getElementById('login-submit').getBoundingClientRect().bottom")
            found["scrollers"] = page.evaluate("getComputedStyle(document.body).overflowY")
            page.evaluate("document.querySelector('.auth-panel').remove()")
            page.add_style_tag(content="*{animation:none!important}")
            found["corners"] = [page.screenshot(clip={"x": x, "y": y, "width": 1, "height": 1}) for x, y in (
                (220, 0), (0, 0), (439, 955))]
            page.reload()
            client = page.context.new_cdp_session(page)
            client.send("DOM.enable")
            client.send("CSS.enable")
            root = client.send("DOM.getDocument")["root"]["nodeId"]
            node = client.send("DOM.querySelector", {"nodeId": root, "selector": "#login-username"})["nodeId"]
            page.evaluate("document.getElementById('login-form').requestSubmit = () => {}")
            client.send("CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": ["autofill"]})
            found["filled"] = page.evaluate(FIELD, "login-username")
            found["own"] = page.evaluate("getComputedStyle(document.getElementById('login-password')).backgroundColor")
            browser.close()
            return found
    finally:
        server.stop()


class LoginPageTests(RoutesHarness):
    async def test_the_keyboard_has_nothing_to_move_and_no_light_is_cut(self) -> None:
        html = (await self.call(None, "GET", "/login")).text
        found = await asyncio.to_thread(_look, html)
        self.assertLess(found["button"], ABOVE_KEYBOARD, "the fields and the button stay above the keyboard")
        self.assertFalse(found["moves"], "a field that moves makes the browser scroll after it")
        self.assertEqual(found["scrollers"], "visible")
        self.assertEqual((found["edges"]["height"], found["edges"]["scrolls"]), (PHONE["height"], 0))
        plain, top, bottom = found["corners"]
        self.assertEqual((top, bottom), (plain, plain), "the lights end before the edges of the page")
        self.assertIn(found["own"], found["filled"][0], "a field the browser filled keeps the colour of the others")
