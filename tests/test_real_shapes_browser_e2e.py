"""REAL browser E2E: a bank card, a group message and the wheel look like what they are, and say nothing twice."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BroadcastLog, LoyaltyTier, LuckyWheelPrize, Setting
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

CARDS = [
    {"id": "c1", "number": "6037991234567890", "holder": "<b>سارا</b>", "enabled": True, "sort": 0},
    {"id": "c2", "number": "6104331234567890", "holder": "علی", "enabled": False, "sort": 1},
]
FACTS = "() => [...document.querySelectorAll('#item-card-body .card-rows .card-row')].map((r) => r.firstElementChild.textContent.trim())"


class RealShapeTests(RoutesHarness):
    async def seed(self, *rows: object) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add_all(rows)
            await session.commit()

    async def page(self, path: str) -> str:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_a_bank_card_is_drawn_and_changed_in_its_window(self) -> None:
        def steps(page: Page) -> dict:
            cards = page.locator(".bank-card")
            texts, off = cards.all_inner_texts(), cards.nth(1).evaluate("el => el.classList.contains('is-off')")
            field = page.locator("[data-bank-cards] [data-pay-dest-json]")
            cards.nth(1).click()
            window = page.locator("#modal-bank-card")
            window.locator('[name="number"]').fill("6037 9912 3456 7890")
            window.locator('[type="submit"]').click()
            refused = window.locator(".flash.err").inner_text()
            window.locator('[name="number"]').fill("۶۱۰۴ ۳۳۱۲ ۳۴۵۶ ۷۸۹۱")
            # The page's own saving is not served here: the list only has to reach the field of the form.
            page.evaluate("() => { window.panelAutosave = null; }")
            window.locator('[type="submit"]').click()
            return {"texts": texts, "off": off, "refused": refused, "saved": json.loads(field.input_value()), "shown": cards.nth(1).inner_text()}

        await self.seed(Setting(key="pay_card_enabled", value="1"), Setting(key="payment_cards", value=json.dumps(CARDS)))
        got = await asyncio.to_thread(_drive, await self.page("/finance?settings=payment"), steps)
        self.assertEqual(len(got["texts"]), 2)
        self.assertIn("بانک ملی", got["texts"][0])
        self.assertIn("6037 9912 3456 7890", got["texts"][0])
        self.assertIn("<b>سارا</b>", got["texts"][0], "a holder's name is text")
        self.assertTrue(got["off"])
        self.assertIn("قبلاً", got["refused"])
        self.assertEqual([(c["id"], c["number"], c["enabled"]) for c in got["saved"]],
                         [("c1", "6037991234567890", True), ("c2", "6104331234567891", False)])
        self.assertIn("6104 3312 3456 7891", got["shown"])

    async def test_a_group_message_opens_with_its_bar_and_its_bubble(self) -> None:
        def steps(page: Page) -> dict:
            page.locator(".li-tap tbody tr").first.click()
            card = page.locator("#item-card-body")
            return {"read": card.locator(".bar-read").evaluate("el => [el.dataset.tone, el.innerText.replace(/\\s+/g, ' ').trim()]"),
                    "parts": card.locator(".share-bar > i").evaluate_all("els => els.map((el) => Number(el.style.getPropertyValue('--w')))"),
                    "bubble": card.locator(".tg-text").inner_text(), "rows": page.locator("#item-card-body .card-rows").inner_text()}

        await self.seed(BroadcastLog(text="<i>سلام</i> ۱ &lt; ۲", audience="all", total=40, ok_count=38, fail_count=2, status="done"))
        got = await asyncio.to_thread(_drive, await self.page("/broadcast"), steps)
        self.assertEqual(got["read"], ["ok", "۳۸ از ۴۰ نفر ارسال شد رسید ۳۸ ناموفق ۲"])
        self.assertEqual(got["parts"], [38, 2])
        self.assertEqual(got["bubble"], "سلام ۱ < ۲", "as its customers read it")
        self.assertEqual(got["rows"].count("ناموفق"), 0, "how many failed is told once")

    async def test_a_message_that_reached_everybody_does_not_repeat_its_result(self) -> None:
        def steps(page: Page) -> list[str]:
            page.locator(".li-tap tbody tr").first.click()
            return page.evaluate(FACTS)

        await self.seed(BroadcastLog(text="سلام", audience="all", total=40, ok_count=40, fail_count=0, status="done"))
        self.assertNotIn("نتیجه", await asyncio.to_thread(_drive, await self.page("/broadcast"), steps))

    async def test_the_owner_sees_the_wheel_of_the_customer(self) -> None:
        def steps(page: Page) -> list[int]:
            return [page.locator(".wheel-view .wheel-seg").count(), page.locator(".wheel-view .wheel-pointer").count()]

        await self.seed(*[LuckyWheelPrize(label=f"جایزه {n}", prize_type="points", prize_value=1, weight=1, enabled=n < 3) for n in range(4)])
        self.assertEqual(await asyncio.to_thread(_drive, await self.page("/loyalty?tab=wheel"), steps), [3, 1])

    async def test_each_level_is_a_medal_with_its_customers(self) -> None:
        def steps(page: Page) -> list[str]:
            return page.locator(".medals > div").all_inner_texts()

        await self.seed(LoyaltyTier(name="بالا", min_points=100, sort_order=1, enabled=True), LoyaltyTier(name="پایین", min_points=0, sort_order=2, enabled=True))
        shown = await asyncio.to_thread(_drive, await self.page("/loyalty?tab=tiers"), steps)
        self.assertEqual([text.split()[0] for text in shown][:2], ["پایین", "بالا"], "from the lowest level up")


if __name__ == "__main__":
    unittest.main()
