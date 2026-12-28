"""REAL browser E2E: every list of a form adds and removes its rows with the same two grey buttons."""

from __future__ import annotations

import json
import unittest

from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, SETTINGS_TABS, TAB_SETTING_GROUPS
from tests.test_delete_reason_browser_e2e import _launch
from tests.test_message_variables_entry import OWNER, _page
from tests.test_psp_gateway_fields_browser_e2e import _serve

CARDS = [{"id": "c1", "card": "6037991234567890", "holder": "A"}, {"id": "c2", "card": "6037997234567890", "holder": "B"}]
LISTS = ("gateways", "crypto")
LOOK = """el => { const s = getComputedStyle(el);
  return [s.backgroundColor, s.color, Math.round(el.getBoundingClientRect().height)]; }"""


def _payment_page() -> str:
    tab_groups = TAB_SETTING_GROUPS["payment"]
    values = {**DEFAULT_SETTINGS, "pay_card_enabled": "1", "pay_crypto_enabled": "1", "card_destinations": json.dumps(CARDS)}
    return _page(
        "settings.html", "/settings", OWNER, query=b"tab=payment", tabs=SETTINGS_TABS, tab="payment",
        is_panel_settings=False, groups={name: SETTING_GROUPS[name] for name in tab_groups},
        tab_groups=tab_groups, values=values,
    )


class FormRowButtonTests(unittest.TestCase):
    def test_lists_add_and_remove_rows_with_one_look(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server, port = _serve(_payment_page())
        try:
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 844})
                    page.goto(f"http://127.0.0.1:{port}/settings?tab=payment")
                    counts, adds, removes = {}, [], []
                    for kind in LISTS:
                        box = page.locator(f'[data-pay-dest="{kind}"]')
                        rows = box.locator("[data-pay-dest-row]")
                        add = box.locator(".ds-add")
                        self.assertEqual(add.count(), 1, kind)
                        before = rows.count()
                        adds.append(add.evaluate(LOOK))
                        add.click()
                        added = rows.count()
                        removes.append(box.locator(".ds-del").last.evaluate(LOOK))
                        counts[kind] = added - before
                    page_tones = page.evaluate(
                        "() => { const s = getComputedStyle(document.documentElement);"
                        " const p = document.createElement('i'); document.body.append(p);"
                        " p.style.color = s.getPropertyValue('--foreground'); return getComputedStyle(p).color; }"
                    )
                finally:
                    browser.close()
        finally:
            server.should_exit = True
        self.assertEqual(counts, {"gateways": 1, "crypto": 1})
        self.assertEqual(adds[0], adds[1])
        self.assertEqual(removes[0], removes[1])
        self.assertEqual(adds[0][1], page_tones, "adding is not coloured")
        self.assertEqual(adds[0][0], removes[0][0], "both stand on the same grey body")


if __name__ == "__main__":
    unittest.main()
