"""The users list: a table with sortable columns on a wide screen, two-line rows on a phone, and what needs action on top."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Plan, UserService
from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

COLUMNS = ["نام", "سرویس", "روز مانده", "حجم", "کیف پول", "وضعیت"]
LOOK = """() => {
  const shown = (el) => el.checkVisibility() && el.getBoundingClientRect().width > 1;
  const text = (el) => el.innerText.replace(/\\s+/g, ' ').trim();
  const heads = [...document.querySelectorAll('.users-ops-table thead th:not(.li-head, .col-select, .col-actions)')].filter(shown);
  const row = document.querySelector('tr[data-uid="2"]');
  const cells = ['name', 'svc', 'exp', 'vol', 'wallet', 'status'].map((c) => row.querySelector('.col-' + c));
  const under = heads.map((h) => { const c = row.querySelector('.' + h.classList[0]);
    return Math.abs(h.getBoundingClientRect().right - c.getBoundingClientRect().right); });
  return { heads: heads.map(text), sortable: heads.map((h) => h.dataset.sortHref), row: cells.filter(shown).map(text),
           under: Math.max(0, ...under), page: document.documentElement.scrollWidth - innerWidth,
           body: text(document.querySelector('.users-ops-table tbody')) };
}"""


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
                self.assertEqual(look["row"], ["سارا 7000000002", "یک‌ماهه", "۲ روز", "۳۰ گیگ", "۲۵٬۰۰۰ تومان", "فعال"])
                self.assertLessEqual(look["under"], 1, "each value stands under its column's name")
                self.assertEqual(look["page"], 0)

    async def test_a_phone_keeps_the_two_line_rows(self) -> None:
        look = (await asyncio.to_thread(_look, await self.html(), (390,)))[390]
        self.assertEqual(look["heads"], [])
        self.assertEqual(look["row"], ["سارا", "یک‌ماهه · ۳۰ گیگ", "۲ روز", "فعال"])

    async def test_only_what_sets_a_person_apart_is_tagged(self) -> None:
        found = await asyncio.to_thread(_look, await self.html(), (1280, 390))
        for width, look in found.items():
            with self.subTest(width=width):
                self.assertIn("دمو", look["body"])
                self.assertIn("مسدود", look["body"])
                for usual in ("کاربر ", "مطمئن", "عادی"):
                    self.assertNotIn(usual, look["body"])

    async def test_what_needs_action_stands_above_the_list_with_its_number(self) -> None:
        def chips(html: str) -> list[str]:
            nav = re.search(r'<nav class="attention-chips".*?</nav>', html, re.S)
            return re.findall(r'<a class="attention-chip[^>]*>', nav.group(0)) if nav else []

        html = await self.html()
        self.assertEqual(len(chips(html)), 1, "nobody is low on volume, so only «نزدیک انقضا» shows")
        self.assertIn('href="/users?filter=expiring"', chips(html)[0])
        self.assertRegex(html, r"نزدیک انقضا <b>۱</b>")
        self.assertIn('href="/users" aria-current="true"', chips(await self.html("?filter=expiring"))[0])
        self.assertEqual(chips(await self.html("?q=مینا")), [], "the number is of the rows the search left")
