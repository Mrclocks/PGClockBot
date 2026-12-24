"""A settings page saves a switch the moment it is tapped, can take it back, and opens a long text in its own window."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Setting
from app.services.users import clear_settings_cache
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

PATH = "/settings?tab=customer_alerts"
# The server is played here: it keeps what was sent and answers with ``window.answer`` (a query string), or not at all.
SERVER = """() => { window.sent = []; window.answer = 'saved=1';
  window.fetch = async (url, options) => { window.sent.push(Object.fromEntries(options.body.entries()));
    if (window.answer === null) throw new TypeError('offline');
    return { url: location.origin + '/settings?' + window.answer, ok: true, status: 200, text: async () => '<div class="main-body"></div>' }; }; }"""
SWITCH = "form[data-autosave] .ui-switch input[type=checkbox]"
STATE = f"""() => {{ const field = document.querySelector('{SWITCH}');
  return {{ on: field.checked, sent: window.sent.map((body) => field.name in body),
    toast: (document.querySelector('.save-toast span') || {{}}).textContent || '',
    bar: document.querySelector('form[data-autosave] .sticky-actions, form[data-autosave] .actions').checkVisibility() }}; }}"""


class SettingsAutosaveTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # Settings are cached for a few seconds, so another test's values could draw this page.
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def drive(self, steps: object, path: str = PATH) -> dict:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return await asyncio.to_thread(_drive, response.text, steps)

    async def test_a_switch_is_saved_at_once_and_can_be_taken_back(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate(SERVER)
            start = page.evaluate(STATE)
            page.locator(".ui-switch:visible").first.click()
            page.wait_for_selector(".save-toast")
            saved = page.evaluate(STATE)
            page.locator(".save-toast button").click()
            page.wait_for_function("() => window.sent.length === 2 && document.querySelector('.save-toast')")
            return {"start": start, "saved": saved, "undone": page.evaluate(STATE)}

        got = await self.drive(steps)
        start = got["start"]["on"]
        self.assertFalse(got["start"]["bar"], "nothing typed, so there is no button to press")
        self.assertEqual((got["saved"]["on"], got["saved"]["sent"], got["saved"]["toast"]), (not start, [not start], "ذخیره شد"))
        self.assertEqual((got["undone"]["on"], got["undone"]["sent"]), (start, [not start, start]))
        self.assertFalse(got["undone"]["bar"])

    async def test_a_refusal_puts_the_switch_back_and_no_answer_is_not_called_saved(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate(SERVER)
            found = {"start": page.evaluate(STATE)["on"]}
            for name, answer in (("refused", "'err=1'"), ("unknown", "null")):
                page.evaluate(f"() => {{ window.answer = {answer}; document.querySelector('.save-toast')?.remove(); }}")
                page.locator(".ui-switch:visible").first.click()
                page.wait_for_selector(".save-toast")
                found[name] = page.evaluate(STATE)
            return found

        got = await self.drive(steps)
        self.assertEqual(got["refused"]["on"], got["start"])
        self.assertIn("ذخیره نشد", got["refused"]["toast"])
        self.assertIn("معلوم نیست", got["unknown"]["toast"])

    async def test_a_long_text_is_a_row_that_opens_and_saves_only_itself(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate(SERVER)
            row = page.locator(".setting-text-row").first
            before = row.locator("small").inner_text()
            row.click()
            area = page.locator("#modal-settings-text textarea")
            name = area.get_attribute("name")
            area.fill("<b>سلام</b> {service_name}")
            page.evaluate("() => { window.answer = 'err=1'; }")
            page.locator("#modal-settings-text [type=submit]").click()
            page.wait_for_selector("#settings-text-form-err:not([hidden])")
            kept = area.input_value()
            page.evaluate("() => { window.answer = 'saved=1'; }")
            page.locator("#modal-settings-text [type=submit]").click()
            page.wait_for_selector(".save-toast")
            page.wait_for_function("() => !document.querySelector('#modal-settings-text.open')")
            return {"before": before, "kept": kept, "after": row.locator("small").inner_text(),
                    "sent": page.evaluate("(name) => window.sent.at(-1)[name]", name),
                    "home": page.evaluate("(name) => document.querySelector(`form[data-autosave] [name=${name}]`).value", name)}

        got = await self.drive(steps)
        text = "<b>سلام</b> {service_name}"
        self.assertEqual(got["before"], "متن پیش‌فرض")
        self.assertEqual(got["kept"], text, "a refusal keeps what was typed")
        self.assertEqual((got["sent"], got["home"]), (text, text))
        self.assertEqual(got["after"], "سلام {service_name}", "the row shows the words, not the tags")

    async def test_a_choice_and_an_order_are_saved_at_once_and_can_be_taken_back(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate(SERVER)
            page.locator(".menu-layout-mode .ui-select-toggle").click()
            page.locator(".ui-select-menu:visible [data-value=classic]").click()
            page.wait_for_selector(".save-toast")
            page.locator(".save-toast button").click()
            page.wait_for_function("() => window.sent.length === 2 && document.querySelector('.save-toast')")
            label = page.locator(".menu-layout-mode .ui-select-label").inner_text()
            keys = "() => [...document.querySelectorAll('#active-list .dnd-item')].map((item) => item.dataset.key)"
            before = page.evaluate(keys)
            page.locator("#active-list .dnd-item").nth(1).locator(".btn-up").click()
            page.wait_for_function("() => window.sent.length === 3 && document.querySelector('.save-toast button')")
            moved = page.evaluate(keys)
            page.locator(".save-toast button").click()
            page.wait_for_function("() => window.sent.length === 4")
            return {"layouts": page.evaluate("() => window.sent.map((body) => body.menu_layout)"), "label": label, "before": before,
                    "moved": moved, "back": page.evaluate(keys), "orders": page.evaluate("() => window.sent.map((body) => body.menu_order)"),
                    "bar": page.locator("#menu-form .sticky-actions").is_visible()}

        got = await self.drive(steps, "/settings?tab=menu")
        before = got["before"]
        moved = [before[1], before[0], *before[2:]]
        self.assertEqual((got["layouts"][:2], got["label"]), (["classic", "compact"], "دوتایی"))
        self.assertEqual((got["moved"], got["back"]), (moved, before))
        self.assertEqual(got["orders"][2:], [",".join(moved), ",".join(before)])
        self.assertFalse(got["bar"])

    async def test_only_the_part_that_was_typed_in_shows_its_button_and_a_section_switch_does_not_reload(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate(SERVER)
            bars = "() => [...document.querySelectorAll('#settings-form .actions')].filter((bar) => bar.checkVisibility()).length"
            start = page.evaluate(bars)
            page.locator("#settings-form .ds-toggle-head .ui-switch").first.click()
            page.wait_for_selector(".save-toast")
            sections = page.locator("#settings-form .ds-sec:has(input[inputmode=numeric]:visible)")
            sections.first.locator("input[inputmode=numeric]:visible").first.fill("7")
            return {"start": start, "sent": page.evaluate("() => (window.sent || []).length"), "bars": page.evaluate(bars),
                    "own": sections.first.locator(".actions").is_visible(), "sections": sections.count()}

        async with async_sessionmaker(self.engine)() as session:
            session.add_all([Setting(key="auto_renew_enabled", value="0"), Setting(key="service_pause_enabled", value="1"),
                             Setting(key="service_transfer_enabled", value="1")])
            await session.commit()
        clear_settings_cache()
        got = await self.drive(steps, "/settings?tab=service_actions")
        self.assertEqual((got["start"], got["sent"]), (0, 1), "the switch is sent in the background, the page stays")
        self.assertGreater(got["sections"], 1)
        self.assertEqual((got["bars"], got["own"]), (1, True))

    async def test_a_switch_that_starts_deleting_asks_first(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate(SERVER)
            page.locator(".ui-switch:has([name=time_on])").click()
            page.wait_for_selector(".ui-modal.open")
            asked = page.locator(".ui-modal.open").inner_text()
            before = page.evaluate("() => window.sent.length")
            page.locator(".ui-modal.open button", has_text="انصراف").click()
            page.wait_for_function("() => !document.querySelector('[name=time_on]').checked")
            return {"asked": asked, "before": before, "after": page.evaluate("() => window.sent.length")}

        got = await self.drive(steps, "/service-cleanup")
        self.assertIn("برای همیشه حذف", got["asked"])
        self.assertEqual((got["before"], got["after"]), (0, 0))
