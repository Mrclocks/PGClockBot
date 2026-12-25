"""The users list: a table with sortable columns on a wide screen, two-line rows on a phone, a whole row that opens
the card, and choosing several customers."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Plan, UserService
from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

if TYPE_CHECKING:
    from playwright.sync_api import Page

COLUMNS = ["نام", "زمان مانده", "حجم مانده", "کیف پول (تومان)"]
LOOK = """() => {
  const shown = (el) => el.checkVisibility() && el.getBoundingClientRect().width > 1;
  const text = (el) => el.innerText.replace(/\\s+/g, ' ').trim();
  const heads = [...document.querySelectorAll('.users-ops-table thead th:not(.li-head, .col-select, .col-actions)')].filter(shown);
  const row = document.querySelector('tr[data-uid="2"]');
  const cells = ['name', 'exp', 'vol', 'wallet'].map((c) => row.querySelector('.col-' + c));
  const under = heads.map((h) => { const c = row.querySelector('.' + h.classList[0]);
    return Math.abs(h.getBoundingClientRect().right - c.getBoundingClientRect().right); });
  return { heads: heads.map(text), sortable: heads.map((h) => h.dataset.sortHref), row: cells.filter(shown).map(text),
           under: Math.max(0, ...under), page: document.documentElement.scrollWidth - innerWidth,
           body: text(document.querySelector('.users-ops-table tbody')) };
}"""


def _drive(html: str, steps: Callable[[Page], object], width: int = 390) -> object:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/users": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(reduced_motion="reduce", viewport={"width": width, "height": 844})
            page.goto(f"http://127.0.0.1:{server.port}/users")
            result = steps(page)
            browser.close()
            return result
    finally:
        server.stop()


def _look(html: str, widths: tuple[int, ...]) -> dict:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/users": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(reduced_motion="reduce")
            found = {}
            for width in widths:
                page.set_viewport_size({"width": width, "height": 900})
                page.goto(f"http://127.0.0.1:{server.port}/users")
                found[width] = page.evaluate(LOOK)
            browser.close()
            return found
    finally:
        server.stop()


class UsersTableTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        now = datetime.now(timezone.utc)
        async with async_sessionmaker(self.engine)() as session:
            session.add(Plan(id=1, name="یک‌ماهه", price=1000, data_limit_gb=30, duration_days=30))
            session.add_all([
                BotUser(id=2, telegram_id=7000000002, referral_code="a", full_name="سارا", wallet_balance=25_000),
                BotUser(id=3, telegram_id=7000000003, referral_code="b", full_name="رضا", is_demo=True),
                BotUser(id=4, telegram_id=7000000004, referral_code="c", full_name="مینا", is_blocked=True),
            ])
            await session.flush()
            session.add(UserService(bot_user_id=2, plan_id=1, pg_username="s2", quota_synced_at=now,
                                    quota_data_limit_bytes=30 * 1024**3, quota_expire_at=now + timedelta(days=2)))
            await session.commit()

    async def html(self, query: str = "") -> str:
        response = await self.call(OWNER_SESSION, "GET", f"/users{query}")
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_a_wide_screen_has_named_sortable_columns_and_no_sideways_scroll(self) -> None:
        found = await asyncio.to_thread(_look, await self.html(), (1280, 1440))
        for width, look in found.items():
            with self.subTest(width=width):
                self.assertEqual(look["heads"], COLUMNS)
                self.assertTrue(all(href.startswith("/users") for href in look["sortable"]))
                self.assertEqual(look["row"], ["سارا مطمئن اعتماد ۷۰", "۲ روز", "۳۰ گیگ", "۲۵٬۰۰۰"])
                self.assertLessEqual(look["under"], 1, "each value stands under its column's name")
                self.assertEqual(look["page"], 0)

    async def test_a_phone_keeps_the_two_line_rows(self) -> None:
        look = (await asyncio.to_thread(_look, await self.html(), (390,)))[390]
        self.assertEqual(look["heads"], [])
        self.assertEqual(look["row"], ["سارا مطمئن اعتماد ۷۰", "۲ روز"])
        self.assertIn("۳۰ گیگ", look["body"])

    async def test_every_customer_has_a_risk_and_a_trust_tag_and_only_an_unusual_state_is_written(self) -> None:
        found = await asyncio.to_thread(_look, await self.html(), (1280, 390))
        for width, look in found.items():
            with self.subTest(width=width):
                self.assertIn("دمو", look["body"])
                self.assertIn("مسدود", look["body"])
                self.assertEqual(look["body"].count("اعتماد ۷۰"), 3)
                # «مطمئن» is not written beside «مسدود».
                self.assertEqual(look["body"].count("مطمئن"), 2)
                for usual in ("کاربر ", "عادی"):
                    self.assertNotIn(usual, look["body"])

    async def test_the_filter_menu_counts_what_needs_action_and_a_filtered_list_says_so(self) -> None:
        html = await self.html()
        menu = re.search(r'<nav class="row-actions-menu filter-menu-list".*?</nav>', html, re.S)[0]
        self.assertRegex(menu, r"نزدیک پایان</span><small>۱</small>")
        self.assertRegex(menu, r"مسدود</span><small>۱</small>")
        self.assertNotIn("برداشتن فیلتر", html)
        filtered = await self.html("?filter=expiring")
        self.assertRegex(filtered, r"۱ از ۳ کاربر")
        self.assertIn("برداشتن فیلتر", filtered)

    async def test_an_empty_search_offers_the_way_back_and_not_a_new_customer(self) -> None:
        html = await self.html("?q=nobody-at-all")
        self.assertIn("چیزی با «nobody-at-all» پیدا نشد", html)
        self.assertIn("پاک کردن جستجو", html)

    async def test_a_tap_anywhere_on_a_row_opens_that_customers_card(self) -> None:
        def steps(page) -> list[str]:
            opened = []
            for spot in (0.05, 0.5, 0.95):
                box = page.locator('tr[data-uid="2"]').bounding_box()
                opened.append(page.evaluate(
                    "([x, y]) => document.elementFromPoint(x, y).closest('[data-modal-load]')?.dataset.modalLoad",
                    [box["x"] + box["width"] * spot, box["y"] + box["height"] / 2],
                ))
            return opened

        opened = await asyncio.to_thread(_drive, await self.html(), steps)
        self.assertEqual(opened, ["/users/2/card?from=users"] * 3)

    async def test_choosing_rows_counts_them_and_the_actions_take_the_bars_place(self) -> None:
        def steps(page) -> dict:
            dock = "document.querySelector('.bottom-dock')"
            found = {"boxes_before": page.locator("tbody .table-select-input:visible").count()}
            page.click("[data-select-toggle]")
            page.locator('tr[data-uid="2"]').click(position={"x": 200, "y": 30})
            page.locator('tr[data-uid="3"]').click(position={"x": 60, "y": 30})
            found["count"] = page.inner_text("[data-select-count]")
            found["modal"] = page.locator("#modal-user-card.open").count()
            found["bar"] = page.locator("[data-table-bulk-bar]").is_visible()
            found["dock"] = page.evaluate(f"getComputedStyle({dock}).visibility")
            page.click("[data-select-toggle]")
            found["checked_after"] = page.locator("tbody .table-select-input:checked").count()
            found["bar_after"] = page.locator("[data-table-bulk-bar]").is_visible()
            found["dock_after"] = page.evaluate(f"getComputedStyle({dock}).visibility")
            return found

        self.assertEqual(await asyncio.to_thread(_drive, await self.html(), steps), {
            "boxes_before": 0, "count": "۲ کاربر انتخاب شد", "modal": 0, "bar": True, "dock": "hidden",
            "checked_after": 0, "bar_after": False, "dock_after": "visible",
        })

    async def test_a_long_press_chooses_the_row_and_does_not_open_it(self) -> None:
        def steps(page) -> list:
            row = page.locator('tr[data-uid="2"]')
            row.dispatch_event("pointerdown", {"pointerType": "touch", "clientX": 100, "clientY": 300})
            page.wait_for_function("document.querySelector('.li-tap').classList.contains('is-selecting')")
            row.dispatch_event("pointerup", {"pointerType": "touch"})
            page.locator('tr[data-uid="2"] .cell-name-link').dispatch_event("click")
            return [page.inner_text("[data-select-count]"), page.locator("#modal-user-card.open").count()]

        self.assertEqual(await asyncio.to_thread(_drive, await self.html(), steps), ["۱ کاربر انتخاب شد", 0])
