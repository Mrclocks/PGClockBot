"""From 1200 up the card of a row stands beside its list: the list stays in use, and the address keeps the open item."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Order, Plan
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

STATE = """() => { const card = document.querySelector('.ui-modal.open:not(.is-closing)'), box = (el) => el.getBoundingClientRect();
  const list = document.querySelector('table.li-tap'), row = document.querySelector('.cell-name-link[aria-current=true]');
  return { open: card ? card.id : '', beside: Boolean(card && card.hasAttribute('data-beside')), locked: document.body.classList.contains('modal-open'),
    apart: !card || box(card.querySelector('.ui-modal-panel')).right <= box(list).left, row: row ? row.textContent.trim() : '',
    name: card ? (card.querySelector('.person-name') || {}).textContent || '' : '', named: new URL(location.href).searchParams.get('card') || '',
    page: document.documentElement.scrollWidth - innerWidth }; }"""


class SideCardTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add(Plan(id=1, name="یک‌ماهه", price=150_000, duration_days=30, data_limit_gb=30))
            session.add_all([BotUser(id=n, telegram_id=7000000000 + n, referral_code=f"r{n}", full_name=name)
                             for n, name in ((2, "سارا"), (3, "رضا"), (4, "لیلا"))])
            await session.flush()
            session.add_all([Order(id=n, user_id=n, plan_id=1, amount=150_000, status="awaiting_approval") for n in (2, 3, 4)])
            await session.commit()

    async def orders(self, steps: object, width: int) -> dict:
        response = await self.call(OWNER_SESSION, "GET", "/finance?tab=orders")
        self.assertEqual(response.status_code, 200)
        return await asyncio.to_thread(_drive, response.text, steps, width)

    async def test_the_arrows_move_between_rows_and_escape_closes(self) -> None:
        def steps(page: Page) -> dict:
            page.locator("tbody tr").first.click()
            got = {"first": page.evaluate(STATE)}
            page.keyboard.press("ArrowDown")
            got["second"] = page.evaluate(STATE)
            page.locator("tbody tr").nth(2).click()
            got["third"] = page.evaluate(STATE)
            page.keyboard.press("ArrowDown")
            got["end"] = page.evaluate(STATE)
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('.ui-modal.open')")
            return {**got, "closed": page.evaluate(STATE), "focus": page.evaluate("() => document.activeElement.textContent.trim()")}

        got = await self.orders(steps, 1280)
        self.assertEqual([got[step]["name"] for step in ("first", "second", "third", "end")], ["لیلا", "رضا", "سارا", "سارا"])
        for step in ("first", "second", "third"):
            state = got[step]
            self.assertEqual((state["beside"], state["locked"], state["apart"], state["page"]), (True, False, True, 0), step)
            self.assertEqual(state["row"], state["name"])
            self.assertTrue(state["named"])
        self.assertEqual((got["closed"]["named"], got["closed"]["row"], got["focus"]), ("", "", "سارا"))

    async def test_the_address_opens_the_same_item_again_and_a_second_step_comes_back_to_it(self) -> None:
        def steps(page: Page) -> dict:
            page.locator("tbody tr").nth(1).click()
            page.goto(page.url)
            page.wait_for_selector(".ui-modal.open")
            got = {"again": page.evaluate(STATE)}
            page.locator("#item-card-body button.card-row").first.click()
            got["customer"] = page.evaluate(STATE)
            page.locator("#modal-user-card .window-back").click()
            page.wait_for_selector("#modal-item-card.open")
            return {**got, "back": page.evaluate(STATE)}

        got = await self.orders(steps, 1280)
        self.assertEqual((got["again"]["name"], got["again"]["beside"]), ("رضا", True))
        self.assertEqual((got["customer"]["open"], got["customer"]["beside"], got["customer"]["locked"]), ("modal-user-card", True, False))
        self.assertEqual((got["back"]["open"], got["back"]["named"], got["back"]["row"]),
                         ("modal-item-card", got["again"]["named"], "رضا"))

    async def test_a_narrower_screen_keeps_the_window_over_the_page(self) -> None:
        def steps(page: Page) -> dict:
            page.locator("tbody tr").first.click()
            return page.evaluate(STATE)

        for width in (390, 1100):
            with self.subTest(width=width):
                got = await self.orders(steps, width)
                self.assertEqual((got["open"], got["beside"], got["locked"], got["named"]), ("modal-item-card", False, True, ""))
