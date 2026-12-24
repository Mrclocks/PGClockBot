"""Sizes and lines of real pages, measured in Chromium: the app renders the page, the shipped styles lay it out."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Order, Payment, Plan
from app.services.resource_cost import JobUsageRow
from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SHORT_NAME = "سارا کاظمی"
JOBS = [JobUsageRow("a", "کار الف", 3, 10, 20, 0, 0, False), JobUsageRow("b", "کار ب", 3, 10, 20, 0, 0, True)]
TABLES = """() => [...document.querySelectorAll('.card-flush')].map((card) => {
  const rows = [...card.querySelector('tbody').rows], px = (el, side) => parseFloat(getComputedStyle(el)[side]);
  const cells = [...rows[0].cells].filter((cell) => cell.offsetWidth);
  return { start: px(cells[0], 'paddingInlineStart'), end: px(cells.at(-1), 'paddingInlineEnd'),
           lowest: Math.min(...rows.map((row) => row.getBoundingClientRect().height)) };
})"""
MENU_GAP = """() => { const [a, b] = [...document.querySelector('.dnd-cols').children].map((c) => c.getBoundingClientRect());
  return Math.round(b.top - a.bottom); }"""
ROWS = """() => [...document.querySelectorAll('td.li-title')].map((cell) => {
  const name = cell.querySelector('[dir=auto]'), id = cell.parentElement.querySelector('.li-sub > .li-only'), tag = cell.querySelector('.person-tag');
  const n = name.getBoundingClientRect(), i = id.getBoundingClientRect(), row = cell.parentElement.getBoundingClientRect();
  return { name: name.textContent.trim(), cut: name.scrollWidth > name.clientWidth, below: i.top >= n.bottom - 4,
           idWhole: /[۰-۹]/.test(id.textContent) && i.width > 0 && i.left >= row.left && i.right <= row.right,
           tag: tag ? tag.textContent.trim() : '',
           tagWhole: !tag || (tag.scrollWidth <= tag.clientWidth && tag.getBoundingClientRect().left >= cell.getBoundingClientRect().left - 1) };
})"""
AMOUNTS = """() => [...document.querySelectorAll('.user-card .card-row-value')].filter((el) => el.textContent.includes('تومان')).map((el) => {
  const range = document.createRange(); range.selectNodeContents(el.firstChild);
  const amount = range.getBoundingClientRect(), unit = el.querySelector('small').getBoundingClientRect();
  const row = el.closest('.card-row').getBoundingClientRect();
  return { sameLine: Math.abs(amount.top + amount.bottom - unit.top - unit.bottom) < 8, inside: unit.left >= row.left && amount.right <= row.right };
})"""


OVERVIEW_FIT = """() => [...document.querySelectorAll('.ov-table .table-wrap')].map((wrap) => {
  const box = wrap.getBoundingClientRect(), last = wrap.querySelector('tbody tr').lastElementChild.getBoundingClientRect();
  return { over: wrap.scrollWidth - wrap.clientWidth, lastColumnInside: last.left >= box.left - 1 && last.width > 0 };
})"""
IDS = """() => [...document.querySelectorAll('.user-card [data-copy] .card-row-value')].map((el) => {
  const row = el.closest('.card-row').getBoundingClientRect(), box = el.getBoundingClientRect();
  const name = el.closest('.card-row').querySelector('.card-row-name').getBoundingClientRect();
  // A label broken inside its word would be two lines high.
  return { text: el.textContent.trim(), whole: el.scrollWidth <= el.clientWidth && box.right <= name.left && name.height < 30,
           inside: box.left >= row.left && box.right <= row.right && box.bottom <= row.bottom };
})"""


def _measure(pages: dict[str, str], scripts: dict[str, str], width: int) -> dict:
    from playwright.sync_api import sync_playwright

    server = _Pages(pages)
    server.start()
    found: dict = {}
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            for path, script in scripts.items():
                page = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
                page.goto(f"http://127.0.0.1:{server.port}{path}")
                page.evaluate("() => document.fonts.ready")
                found[path] = page.evaluate(script)
            browser.close()
    finally:
        server.stop()
    return found


class RealPageMeasureTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([
                BotUser(id=1, telegram_id=101, referral_code="u1", full_name=SHORT_NAME, wallet_balance=12_850_000),
                BotUser(id=2, telegram_id=102, referral_code="u2", full_name=SHORT_NAME * 5, is_demo=True),
                Plan(id=1, name="یک‌ماهه ۳۰ گیگ", price=99_000, data_limit_gb=30, duration_days=30),
            ])
            await session.flush()
            for number, user in ((9101, 1), (9102, 2)):
                session.add(Order(id=number, user_id=user, plan_id=1, amount=450_000, status="delivered"))
                await session.flush()
                session.add(Payment(id=number, order_id=number, user_id=user, amount=450_000, method="card", status="approved"))
            await session.commit()

    async def measure(self, scripts: dict[str, str], width: int) -> dict:
        pages = {}
        for path in scripts:
            response = await self.call(OWNER_SESSION, "GET", path)
            self.assertEqual(response.status_code, 200, path)
            pages[path.replace("?tab=", "/")] = response.text
        scripts = {path.replace("?tab=", "/"): script for path, script in scripts.items()}
        return await asyncio.to_thread(_measure, pages, scripts, width)

    async def test_overview_tables_keep_16_at_the_edge_and_60_a_row(self) -> None:
        for width in (320, 1280):
            with self.subTest(width=width), patch("app.api.bot_overview_pages.job_usage_rows", return_value=JOBS):
                tables = (await self.measure({"/dashboard": TABLES}, width))["/dashboard"]
                self.assertEqual(len(tables), 3)
                for table in tables:
                    self.assertEqual((table["start"], table["end"]), (16, 16))
                    self.assertGreaterEqual(table["lowest"], 60)

    async def test_at_320_every_overview_column_is_inside_its_card(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add(Payment(id=9103, user_id=1, amount=12_850_000, method="card", status="pending", is_wallet_topup=True))
            await session.commit()
        jobs = [JobUsageRow("a", "پیگیری پرداخت «بزن به کارت»", 3, 1210, 2000, 4, 2, True)]
        for width in (320, 390):
            with self.subTest(width=width), patch("app.api.bot_overview_pages.job_usage_rows", return_value=jobs):
                tables = (await self.measure({"/dashboard": OVERVIEW_FIT}, width))["/dashboard"]
                self.assertEqual(tables, [{"over": 0, "lastColumnInside": True}] * 3)

    async def test_the_two_menu_cards_are_20_apart(self) -> None:
        found = await self.measure({"/settings?tab=menu": MENU_GAP}, 390)
        self.assertEqual(list(found.values()), [20])

    async def test_the_number_is_whole_on_line_two_and_a_long_name_gives_way_to_the_tag(self) -> None:
        lists = {"/finance?tab=orders": ROWS, "/finance?tab=payments": ROWS}
        for width in (320, 390):
            for path, rows in (await self.measure(lists, width)).items():
                with self.subTest(width=width, path=path):
                    self.assertEqual(sorted(row["tag"] for row in rows), ["", "دمو"])
                    for row in rows:
                        self.assertEqual((row["below"], row["idWhole"], row["tagWhole"]), (True, True, True))
                        self.assertEqual(row["cut"], row["name"] != SHORT_NAME)

    async def card_page(self) -> str:
        body = (await self.call(OWNER_SESSION, "GET", "/users/1/card?from=users")).text
        styles = "".join(f'<link rel="stylesheet" href="/static/{name}.css">' for name in ("panel", "panel-ds", "panel-look", "panel-rows"))
        # The window leaves the card 304 of a 320px phone, 16 inside it.
        return (f'<!doctype html><html lang="fa" dir="rtl" data-theme="light"><meta charset="utf-8">{styles}'
                f'<body><div class="ui-modal-panel ds">{body}</div></body></html>')

    async def test_a_username_and_the_telegram_id_are_whole_in_the_user_card(self) -> None:
        for username in ("customer_long1", "a_very_long_username_for_test_01"):
            async with async_sessionmaker(self.engine)() as session:
                await session.execute(update(BotUser).where(BotUser.id == 1).values(username=username, telegram_id=7000000901))
                await session.commit()
            page = await self.card_page()
            for width in (320, 390):
                ids = (await asyncio.to_thread(_measure, {"/card": page}, {"/card": IDS}, width))["/card"]
                with self.subTest(width=width, username=username):
                    self.assertEqual([row["text"] for row in ids], [f"@{username}", "7000000901"])
                    self.assertTrue(all(row["whole"] and row["inside"] for row in ids), ids)

    async def test_no_line_of_the_user_card_starts_with_a_dot(self) -> None:
        page = await self.card_page()
        self.assertIn("۱ سفارش", page)
        self.assertNotRegex(page, r'<small class="count">\s*·')

    async def test_toman_stays_on_the_line_of_its_amount_in_the_user_card(self) -> None:
        page = await self.card_page()
        for width in (320, 390):
            amounts = (await asyncio.to_thread(_measure, {"/card": page}, {"/card": AMOUNTS}, width))["/card"]
            with self.subTest(width=width):
                self.assertEqual(amounts, [{"sameLine": True, "inside": True}] * 2)
