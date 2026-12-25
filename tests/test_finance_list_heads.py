"""The finance lists: the browser title names the open page, the number on top is the whole list, a line has no blanks."""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Order, Payment, Plan
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

TITLES = {
    "tab=orders": "سفارش‌ها", "tab=payments": "پرداخت‌ها", "tab=waiting": "رسیدهای منتظر", "tab=reports": "گزارش مالی",
    "tab=waiting&settings=list": "تنظیمات مالی", "tab=orders&settings=payment": "تنظیمات مالی",
}
ROWS = 53


class FinanceListHeadTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add(BotUser(id=20, telegram_id=1020, referral_code="b20", full_name="سارا"))
            session.add(Plan(id=1, name="یک‌ماهه", price=1000, data_limit_gb=30, duration_days=30))
            await session.flush()
            for number in range(1, ROWS + 1):
                # The newest order has neither a plan nor a method yet; the one before it has both.
                bare = number == ROWS
                session.add(Order(id=number, user_id=20, amount=1000, status="pending", plan_id=None if bare else 1,
                                  payment_method=None if bare else "card"))
            await session.flush()
            session.add_all([Payment(id=n, order_id=n, user_id=20, amount=1000, method="card", status="approved")
                             for n in range(1, ROWS + 1)])
            await session.commit()

    async def html(self, query: str) -> str:
        response = await self.call(OWNER_SESSION, "GET", f"/finance?{query}")
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_browser_title_names_the_open_page(self) -> None:
        for query, title in TITLES.items():
            with self.subTest(query=query):
                found = re.search(r"<title>(.*?)</title>", await self.html(query), re.S)
                self.assertTrue(found.group(1).strip().startswith(title), found.group(1))

    async def test_the_number_on_top_is_the_whole_list(self) -> None:
        for tab, noun in (("orders", "سفارش"), ("payments", "پرداخت")):
            for page in (1, 2):
                with self.subTest(tab=tab, page=page):
                    self.assertIn(f'<span class="li-count" data-select-count>۵۳ {noun}</span>', await self.html(f"tab={tab}&page={page}"))

    async def test_line_two_of_an_order_names_only_what_is_known(self) -> None:
        html = await self.html("tab=orders")
        cells = re.findall(r'<td class="col-hide-sm li-sub".*?</td>', html, re.S)
        phone = [re.sub(r"\s+", " ", re.sub(r'<span class="li-hide">.*?</span>|<[^>]+>|{#.*?#}', "", cell, flags=re.S)).strip()
                 for cell in cells[:2]]
        # The number is what the list is searched by; the way of payment is a line of the card.
        self.assertEqual(phone[0], "سفارش ۵۳")
        self.assertEqual(phone[1], "سفارش ۵۲ یک‌ماهه")
