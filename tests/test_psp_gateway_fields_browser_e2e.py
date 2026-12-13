"""REAL browser E2E: an online gateway row shows only its own provider's fields, with switches.

The payment settings page is rendered by the panel's own templates and served with the real static
files, so panel.js builds the rows and panel-ds.js follows provider changes.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.services.blupal_webhook import SHOP_MISSING_HINT
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, SETTINGS_TABS, TAB_SETTING_GROUPS
from tests.test_delete_reason_browser_e2e import _free_port, _launch
from tests.test_message_variables_entry import OWNER, _page

ROOT = Path(__file__).resolve().parents[1]
HOOK = "https://panel.example/payments/settlement/blupal/0/webhook/" + "a" * 64
VARIZA_HOOK = "https://panel.example/payments/settlement/variza/0/webhook/" + "b" * 64
GATEWAYS = [
    {"id": "g1", "name": "SunPay", "provider": "sunpay", "merchant_id": "k", "pay_url": "https://pay.example"},
    {"id": "g2", "name": "TonPays", "provider": "tonpays", "merchant_id": "k", "webhook_secret": "w"},
    {"id": "g3", "name": "Tetraminator", "provider": "tetraminator", "merchant_id": "k"},
    {"id": "g4", "name": "BluPal", "provider": "blupal", "merchant_id": "k"},
    {"id": "g5", "name": "Aqayepardakht", "provider": "aqayepardakht", "merchant_id": "k"},
    {"id": "g6", "name": "AbanGateway", "provider": "abangateway", "merchant_id": "k", "webhook_secret": "w"},
    {"id": "g7", "name": "NOWPayments", "provider": "nowpayments", "merchant_id": "k", "webhook_secret": "w"},
    {"id": "g8", "name": "CubePay", "provider": "cubepay", "merchant_id": "k"},
]
# A shop keeps at most eight gateways, so the rows that do not fit get their own page.
HOOK_GATEWAYS = [
    {"id": "h1", "name": "BluPal", "provider": "blupal", "merchant_id": "k"},
    {"id": "h2", "name": "Variza", "provider": "variza", "merchant_id": "k", "webhook_secret": "w"},
    {"id": "h3", "name": "AtlasPay", "provider": "atlaspay", "merchant_id": "k"},
]
# panel.js parks a label's native <select> right after the label, outside it.
VISIBLE_FIELDS = """row => Array.from(row.querySelectorAll('.pay-dest-fields > :is(label, .form-field)'))
  .filter(label => label.offsetParent !== null)
  .map(label => (label.querySelector('[class*="pay-dest-psp-"]') || label.nextElementSibling)
    .className.match(/pay-dest-psp-[a-z-]+/)[0])"""
VISIBLE_NOTES = """row => Array.from(row.querySelectorAll('.pay-dest-fields small.muted'))
  .filter(note => note.offsetParent !== null).map(note => note.textContent)"""
BLUPAL_COPY = ".magic-link-item:has(.pay-dest-psp-blupal-url) .magic-link-copy"
VARIZA_COPY = ".magic-link-item:has(.pay-dest-psp-variza-url) .magic-link-copy"
PICK_ZARINPAL = """row => { const select = row.querySelector('.pay-dest-psp-provider');
  select.value = 'zarinpal'; select.dispatchEvent(new Event('change', { bubbles: true })); }"""


def _payment_settings_html(
    hook: str = HOOK, hint: str = "", gateways: list[dict[str, str]] = GATEWAYS
) -> str:
    tab_groups = TAB_SETTING_GROUPS["payment"]
    values = {**DEFAULT_SETTINGS, "pay_psp_enabled": "1", "psp_gateways": json.dumps(gateways)}
    return _page(
        "settings.html", "/settings", OWNER, query=b"tab=payment", tabs=SETTINGS_TABS, tab="payment",
        is_panel_settings=False, groups={name: SETTING_GROUPS[name] for name in tab_groups},
        tab_groups=tab_groups, values=values, blupal_webhook_url=hook, blupal_webhook_hint=hint,
        variza_webhook_url=hook and VARIZA_HOOK,
    )


def _serve(html: str) -> tuple[uvicorn.Server, int]:
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=str(ROOT / "app" / "web" / "static")), name="static")

    @app.get("/settings")
    async def settings() -> HTMLResponse:
        return HTMLResponse(html)

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return server, port


class OnlineGatewayFieldsTests(unittest.TestCase):
    def test_each_row_shows_only_its_providers_fields_and_follows_a_change(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server, port = _serve(_payment_settings_html())
        try:
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 844})
                    errors: list[str] = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(f"http://127.0.0.1:{port}/settings?tab=payment")
                    rows = page.locator('[data-pay-dest="psp"] [data-pay-dest-row]')
                    sunpay = rows.nth(0).evaluate(VISIBLE_FIELDS)
                    tonpays = rows.nth(1).evaluate(VISIBLE_FIELDS)
                    tetra = rows.nth(2).evaluate(VISIBLE_FIELDS)
                    blu = rows.nth(3).evaluate(VISIBLE_FIELDS)
                    aqaye = rows.nth(4).evaluate(VISIBLE_FIELDS)
                    aban = rows.nth(5).evaluate(VISIBLE_FIELDS)
                    nowpayments = rows.nth(6).evaluate(VISIBLE_FIELDS)
                    cubepay = rows.nth(7).evaluate(VISIBLE_FIELDS)
                    hook = rows.nth(3).locator(".pay-dest-psp-blupal-url")
                    self.assertEqual(hook.input_value(), HOOK)
                    self.assertFalse(hook.is_editable())
                    copy_target = rows.nth(3).locator(BLUPAL_COPY).get_attribute("data-copy")
                    notes = [rows.nth(index).evaluate(VISIBLE_NOTES) for index in range(8)]
                    rows.nth(1).evaluate(PICK_ZARINPAL)
                    zarinpal = rows.nth(1).evaluate(VISIBLE_FIELDS)
                    checkboxes_outside_switches = page.locator(
                        '[data-pay-dest="psp"] input[type="checkbox"]:not(.ui-switch input)'
                    ).count()
                    saved = json.loads(page.locator('[data-pay-dest="psp"] [data-pay-dest-json]').input_value())
                finally:
                    browser.close()
        finally:
            server.should_exit = True
        self.assertEqual(errors, [])
        common = ["pay-dest-psp-name", "pay-dest-psp-provider"]
        self.assertEqual(sunpay, [*common, "pay-dest-psp-key", "pay-dest-psp-url", "pay-dest-psp-method", "pay-dest-psp-enabled"])
        self.assertEqual(
            tonpays, [*common, "pay-dest-psp-key", "pay-dest-psp-webhook", "pay-dest-psp-webhook-clear", "pay-dest-psp-enabled"]
        )
        self.assertNotIn(HOOK, json.dumps(saved))
        self.assertEqual(blu, [*common, "pay-dest-psp-key", "pay-dest-psp-blupal-url", "pay-dest-psp-enabled"])
        self.assertEqual(tetra, [*common, "pay-dest-psp-key", "pay-dest-psp-enabled"])
        self.assertEqual(aqaye, [*common, "pay-dest-psp-key", "pay-dest-psp-sandbox", "pay-dest-psp-enabled"])
        self.assertEqual(
            aban,
            [*common, "pay-dest-psp-key", "pay-dest-psp-webhook", "pay-dest-psp-webhook-clear", "pay-dest-psp-enabled"],
        )
        self.assertEqual(
            nowpayments,
            [*common, "pay-dest-psp-key", "pay-dest-psp-webhook", "pay-dest-psp-webhook-clear", "pay-dest-psp-enabled"],
        )
        self.assertEqual(cubepay, [*common, "pay-dest-psp-key", "pay-dest-psp-enabled"])
        self.assertEqual(zarinpal, [*common, "pay-dest-psp-key", "pay-dest-psp-sandbox", "pay-dest-psp-enabled"])
        self.assertEqual(checkboxes_outside_switches, 0, "on/off fields are switches")
        self.assertEqual(copy_target, HOOK)
        self.assertEqual(notes[0], [])
        self.assertEqual(len(notes[2]), 1)
        self.assertIn("HTTPS", notes[2][0])
        self.assertEqual(len(notes[3]), 2)
        self.assertIn("blu_live_", notes[3][0])
        self.assertEqual(len(notes[4]), 1)
        self.assertIn("تومان", notes[4][0])
        self.assertEqual(len(notes[5]), 1)
        self.assertIn("ag_live_", notes[5][0])
        self.assertEqual(len(notes[6]), 1)
        self.assertIn("USDT", notes[6][0])
        self.assertEqual(len(notes[7]), 1)
        self.assertIn("HTTPS", notes[7][0])
        self.assertEqual(
            [entry["provider"] for entry in saved],
            ["sunpay", "zarinpal", "tetraminator", "blupal", "aqayepardakht", "abangateway", "nowpayments", "cubepay"],
        )

    def test_variza_row_offers_its_own_webhook_address_and_requires_the_secret(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server, port = _serve(_payment_settings_html(gateways=HOOK_GATEWAYS))
        try:
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 844})
                    errors: list[str] = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(f"http://127.0.0.1:{port}/settings?tab=payment")
                    rows = page.locator('[data-pay-dest="psp"] [data-pay-dest-row]')
                    blupal_copy = rows.nth(0).locator(BLUPAL_COPY).get_attribute("data-copy")
                    variza = rows.nth(1).evaluate(VISIBLE_FIELDS)
                    variza_copy = rows.nth(1).locator(VARIZA_COPY).get_attribute("data-copy")
                    notes = rows.nth(1).evaluate(VISIBLE_NOTES)
                    atlas = rows.nth(2).evaluate(VISIBLE_FIELDS)
                    saved = json.loads(page.locator('[data-pay-dest="psp"] [data-pay-dest-json]').input_value())
                finally:
                    browser.close()
        finally:
            server.should_exit = True
        self.assertEqual(errors, [])
        self.assertEqual(
            variza,
            [
                "pay-dest-psp-name", "pay-dest-psp-provider", "pay-dest-psp-key", "pay-dest-psp-variza-url",
                "pay-dest-psp-webhook", "pay-dest-psp-webhook-clear", "pay-dest-psp-enabled",
            ],
        )
        self.assertEqual(blupal_copy, HOOK)
        self.assertEqual(variza_copy, VARIZA_HOOK)
        self.assertEqual(len(notes), 2)
        self.assertIn("Webhook Secret", notes[0])
        self.assertIn("الزامی", notes[1])
        self.assertNotIn(VARIZA_HOOK, json.dumps(saved))
        self.assertEqual(atlas, ["pay-dest-psp-name", "pay-dest-psp-provider", "pay-dest-psp-key", "pay-dest-psp-enabled"])
        self.assertEqual([entry["provider"] for entry in saved], ["blupal", "variza", "atlaspay"])

    def test_blupal_row_without_public_https_explains_instead_of_offering_a_copy(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server, port = _serve(_payment_settings_html(hook="", hint=SHOP_MISSING_HINT, gateways=HOOK_GATEWAYS))
        try:
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 844})
                    page.goto(f"http://127.0.0.1:{port}/settings?tab=payment")
                    row = page.locator('[data-pay-dest="psp"] [data-pay-dest-row]').nth(0)
                    copy_buttons = row.locator(".magic-link-copy").count()
                    value = row.locator(".pay-dest-psp-blupal-url").input_value()
                    notes = row.evaluate(VISIBLE_NOTES)
                    variza_row = page.locator('[data-pay-dest="psp"] [data-pay-dest-row]').nth(1)
                    variza_value = variza_row.locator(".pay-dest-psp-variza-url").input_value()
                    variza_notes = variza_row.evaluate(VISIBLE_NOTES)
                finally:
                    browser.close()
        finally:
            server.should_exit = True
        self.assertEqual(copy_buttons, 0)
        self.assertEqual(value, "—")
        self.assertIn(SHOP_MISSING_HINT, notes)
        self.assertEqual(variza_value, "—")
        self.assertTrue(any("الزامی" in note for note in variza_notes))


if __name__ == "__main__":
    unittest.main()
