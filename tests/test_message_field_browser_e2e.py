"""REAL browser E2E: the field of a message text answers a touch by itself and keeps Persian right to left."""

from __future__ import annotations

import asyncio
import unittest
from typing import TYPE_CHECKING

from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

# Every field of the page with a bar, or the one of the window that holds it.
PAGES = ("/broadcast", "/campaigns", "/settings?tab=messages")
PRESSED = """(field) => [...field.parentElement.querySelectorAll('[data-msg-tag]')].filter((b) => b.matches(':hover, :active')).length"""
TOUCH_LABEL = "(field) => { field.value = 'سلام'; field.closest('label').click(); return [field.value, document.activeElement === field]; }"
LABELS = "() => [...document.querySelectorAll('textarea[data-msg-editor]')].filter((f) => f.closest('label')).every((f) => f.closest('label').control === f)"


class MessageFieldTests(RoutesHarness):
    async def drive(self, path: str, steps) -> object:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return await asyncio.to_thread(_drive, response.text, steps)

    async def test_every_label_belongs_to_its_field_and_not_to_the_bar(self) -> None:
        for path in PAGES:
            with self.subTest(path=path):
                found = await self.drive(path, lambda page: [page.locator("textarea[data-msg-editor]").count(), page.evaluate(LABELS)])
                self.assertGreater(found[0], 0)
                self.assertTrue(found[1])

    async def test_touching_the_field_presses_no_button_and_changes_no_text(self) -> None:
        def steps(page: Page) -> dict:
            page.evaluate("() => openModal(document.querySelector('textarea[data-msg-editor]').closest('.ui-modal').id)")
            page.wait_for_timeout(500)
            field = page.locator("textarea[data-msg-editor]").first
            field.scroll_into_view_if_needed()
            box = field.bounding_box()
            page.mouse.move(box["x"] + 20, box["y"] + 20)
            page.mouse.down()
            pressed = field.evaluate(PRESSED)
            page.mouse.up()
            return {"pressed": pressed, "label": field.evaluate(TOUCH_LABEL)}

        got = await self.drive("/campaigns", steps)
        self.assertEqual(got, {"pressed": 0, "label": ["سلام", True]})

    async def test_a_bold_first_word_leaves_the_text_right_to_left(self) -> None:
        def steps(page: Page) -> list[str]:
            page.evaluate("() => openModal('modal-bc-new')")
            page.wait_for_timeout(500)
            field, seen = page.locator("#bc-text"), []
            for text in ("", "سلام دوست", "hello"):
                field.fill(text)
                field.evaluate("(f) => f.setSelectionRange(0, 4)")
                if text:
                    page.locator("#modal-bc-new [data-msg-tag=bold]").click()
                seen.append(field.evaluate("(f) => getComputedStyle(f).direction"))
            return seen

        self.assertEqual(await self.drive("/broadcast", steps), ["rtl", "rtl", "ltr"])


if __name__ == "__main__":
    unittest.main()
