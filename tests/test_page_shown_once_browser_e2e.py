"""A page is seen once, in its final shape: nothing is drawn, moved or replaced after the first paint."""

from __future__ import annotations

import asyncio
import html
import json
import re
from typing import TYPE_CHECKING

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, EntryApproval, ResellerProfile
from tests.test_entry_approval import PERMS_WITH_APPROVAL
from tests.test_panel_safe_speed import render_dashboard_shell
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page

FIRST = """() => ({ paint: performance.getEntriesByName('first-contentful-paint')[0].startTime,
  moved: window.__moved.reduce((sum, value) => sum + value, 0),
  card: !document.getElementById('ea-requests').hidden, rows: document.querySelectorAll('#ea-body [data-ea-id]').length })"""
WATCH = """window.__moved = [];
new PerformanceObserver((list) => list.getEntries().forEach((entry) => window.__moved.push(entry.value))).observe({ type: 'layout-shift', buffered: true });"""
LATE_MS = 600
STUCK_MS = 6000
SHAPES = """() => [...document.querySelectorAll('.page-head-main, .page-head-actions > .btn, .page-more > .btn')]
  .filter((el) => el.checkVisibility()).map((el) => { const look = getComputedStyle(el);
    return [Math.round(el.getBoundingClientRect().height), look.backdropFilter !== 'none', look.backgroundImage]; })"""
FOOT = """() => { document.documentElement.style.setProperty('--motion-fast', '0s');
  const shown = [...document.querySelectorAll('.main-body > *')].filter((el) => el.checkVisibility() && el.getBoundingClientRect().height);
  return Math.round(document.querySelector('.site-footer').firstElementChild.getBoundingClientRect().top - shown.at(-1).getBoundingClientRect().bottom); }"""


def _reload_with_late(script: str, delay_ms: int) -> Callable[[Page], dict]:
    def steps(page: Page) -> dict:
        def late(route: object) -> None:
            page.wait_for_timeout(delay_ms)
            route.continue_()

        page.add_init_script(WATCH)
        page.route(f"**/{script}*", late)
        page.reload(wait_until="commit")
        page.wait_for_function("performance.getEntriesByName('first-contentful-paint').length")
        page.wait_for_timeout(300)
        return page.evaluate(FIRST)

    return steps


def _chart_heights(page: Page) -> tuple[list[float], list[float]]:
    """Heights of the chart cards as the server sent them, and once the script has drawn them."""
    read = "() => [...document.querySelectorAll('[data-sales-chart]')].map((el) => Math.round(el.getBoundingClientRect().height))"
    after = page.evaluate(read)
    page.route("**/sales-chart.js*", lambda route: route.abort())
    page.reload()
    return page.evaluate(read), after


class PageShownOnceTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([
                BotUser(id=2, telegram_id=7000000002, referral_code="a", full_name="سارا <b>"),
                BotUser(id=3, telegram_id=7000000003, referral_code="b", full_name="رضا", reseller_id=5),
            ])
            await session.flush()
            session.add_all([EntryApproval(shop_key=0, bot_user_id=2, status="pending"),
                             EntryApproval(shop_key=5, bot_user_id=3, status="pending")])
            await session.commit()
        await self.permissions(PERMS_WITH_APPROVAL)

    async def permissions(self, keys: str) -> None:
        async with async_sessionmaker(self.engine)() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(web_permissions=keys))
            await session.commit()

    async def limits(self, session: dict = OWNER_SESSION, path: str = "/settings") -> str:
        response = await self.call(session, "GET", f"{path}?tab=limits")
        self.assertEqual(response.status_code, 200)
        return response.text

    @staticmethod
    def first_names(page: str) -> list[str]:
        found = re.search(r'id="ea-requests"[^>]*data-first="([^"]*)"', page)
        return [row["customer_name"] for row in json.loads(html.unescape(found.group(1)))["requests"]] if found else []

    async def test_the_first_paint_waits_for_what_the_scripts_draw_and_nothing_moves_after_it(self) -> None:
        page = await self.limits()
        found = await asyncio.to_thread(_drive, page, _reload_with_late("entry-approval-admin.js", LATE_MS))
        self.assertGreaterEqual(found["paint"], LATE_MS)
        self.assertEqual((found["card"], found["rows"]), (True, 1))
        self.assertLess(found["moved"], 0.01)

    async def test_a_script_that_does_not_come_holds_the_page_back_only_for_a_moment(self) -> None:
        page = await self.limits()
        found = await asyncio.to_thread(_drive, page, _reload_with_late("header-motion.js", STUCK_MS))
        self.assertLess(found["paint"], STUCK_MS - 1000)

    async def test_the_list_sent_with_the_page_is_only_the_own_shops(self) -> None:
        self.assertEqual(self.first_names(await self.limits()), ["سارا <b>"])
        self.assertEqual(self.first_names(await self.limits(SHOP_SESSION, "/shop-settings")), ["رضا"])

    async def test_staff_who_may_not_decide_get_no_list(self) -> None:
        await self.permissions("dashboard,shop_settings")
        page = await self.limits(SHOP_SESSION, "/shop-settings")
        self.assertNotIn("data-first=", page)
        self.assertNotIn("رضا", page)

    async def test_every_shape_of_the_desktop_header_is_the_same_glass(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/users")
        shapes = await asyncio.to_thread(_drive, response.text, lambda page: page.evaluate(SHAPES), 1280)
        self.assertGreater(len(shapes), 2)
        self.assertEqual({tuple(shape) for shape in shapes}, {(54, True, shapes[0][2])})

    async def test_the_footer_stands_as_far_from_the_content_on_a_desktop_as_on_a_phone(self) -> None:
        page = await self.limits()
        for width in (390, 1280):
            with self.subTest(width=width):
                self.assertEqual(await asyncio.to_thread(_drive, page, lambda view: view.evaluate(FOOT), width), 20)

    def test_a_dashboard_on_its_way_says_nothing_it_does_not_know(self) -> None:
        for template in ("home.html", "reseller_home.html", "pg_home.html"):
            with self.subTest(template=template):
                page = render_dashboard_shell(template)
                self.assertNotIn("کاری منتظر شما نیست", page)
                self.assertNotIn("<strong>۰</strong>", page)
                self.assertIn('class="wait', page)
                self.assertRegex(page, r'<div class="sr-only" id="panel-widget-status"')

    async def test_a_chart_has_its_final_height_before_it_is_drawn(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/finance?tab=reports")
        self.assertEqual(response.status_code, 200)
        self.assertIn("data-sales-chart", response.text)
        before, after = await asyncio.to_thread(_drive, response.text, _chart_heights, 1280)
        self.assertGreater(len(before), 1)
        self.assertEqual(before, after)
