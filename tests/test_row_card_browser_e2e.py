"""One touch on a row of any list opens its card: the facts of the row, its own actions, and the person behind it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, ChargeCode, Order, Payment, Plan
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

OPEN = "() => [...document.querySelectorAll('.ui-modal.open:not(.is-closing)')].map((el) => el.id)"
CARD = """() => { const card = document.getElementById('item-card-body');
  const text = (el) => el.textContent.replace(/\\s+/g, ' ').trim();
  return { title: text(document.getElementById('item-card-title')), name: text(card.querySelector('.person-name, .ticket-main b')),
           buttons: [...card.querySelectorAll('.card-buttons .btn')].map(text),
           last: [...card.querySelectorAll('.card-actions .btn')].map(text).pop(),
           facts: Object.fromEntries([...card.querySelectorAll('.card-rows .card-row')]
             .map((row) => [text(row.firstElementChild), text(row.children[1] || row)])) }; }"""
# How many of the row's own forms are in the row, and how many exist on the page: moved, never copied.
FORMS = """() => { const all = [...document.querySelectorAll('form[action*="/charge-codes/"], form[action*="/gift-codes/"]')]
  .map((f) => f.getAttribute('action')); return all.length - new Set(all).size; }"""
OVERLAP = """() => [...document.querySelectorAll('.li-tap > tbody > tr')].flatMap((row) => {
  const boxes = [...row.cells].filter((c) => c.checkVisibility() && c.colSpan === 1).map((c) => c.getBoundingClientRect()).filter((r) => r.width > 1);
  return boxes.flatMap((a, i) => boxes.slice(i + 1).filter((b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 2
    && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 4)); }).length"""


class RowCardTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([
                Plan(id=1, name="یک‌ماهه", price=150_000, duration_days=30, data_limit_gb=30),
                BotUser(id=2, telegram_id=7000000002, referral_code="a", full_name="<b>سارا</b>", is_blocked=True),
                ChargeCode(id=1, code="NOROOZ", amount=0, kind="discount", percent=20, is_active=False),
                ChargeCode(id=2, code="WELCOME", amount=50_000, kind="charge", is_active=True),
            ])
            await session.flush()
            session.add(Order(id=9, user_id=2, plan_id=1, amount=150_000, status="awaiting_approval"))
            await session.commit()

    async def page(self, path: str) -> str:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_a_code_opens_with_its_facts_and_actions_and_leaves_no_copy_behind(self) -> None:
        def steps(page: Page) -> dict:
            row = page.locator("tr", has_text="NOROOZ")
            row.click()
            first = page.evaluate(CARD)
            copies = page.evaluate(FORMS)
            page.locator("#modal-item-card [data-modal-close]").last.click()
            closed = page.evaluate(OPEN)
            page.locator("tr", has_text="WELCOME").click()
            return {"first": first, "copies": copies, "closed": closed, "second": page.evaluate(CARD)}

        got = await asyncio.to_thread(_drive, await self.page("/gift-codes"), steps)
        self.assertEqual((got["first"]["title"], got["first"]["name"]), ("کد", "NOROOZ"))
        self.assertEqual(got["first"]["buttons"][0], "ویرایش")
        self.assertEqual(got["first"]["last"], "حذف", "what cannot be undone is last")
        self.assertEqual(got["first"]["facts"]["وضعیت"], "خاموش")
        self.assertFalse({"مبلغ", "شرایط", "انقضا"} & set(got["first"]["facts"]), "what the ticket says is not said again")
        self.assertEqual((got["copies"], got["closed"]), (0, []))
        self.assertEqual(got["second"]["name"], "WELCOME")
        self.assertEqual(got["second"]["facts"]["وضعیت"], "روشن", "the card says the usual state that the row leaves out")

    async def test_an_order_opens_its_own_card_and_the_customer_from_there(self) -> None:
        def steps(page: Page) -> dict:
            tag = page.locator("tr .person-tag").first.inner_text()
            page.locator("tr", has_text="سارا").click()
            card = page.evaluate(CARD)
            page.locator("#item-card-body button.card-row").first.click()
            return {"tag": tag, "card": card, "open": page.evaluate(OPEN)}

        got = await asyncio.to_thread(_drive, await self.page("/finance?tab=orders"), steps)
        self.assertEqual(got["tag"], "مسدود")
        self.assertEqual((got["card"]["title"], got["card"]["name"]), ("سفارش", "<b>سارا</b>"), "the name stays text")
        self.assertEqual(got["card"]["facts"]["شماره"], "۹")
        self.assertIn("modal-user-card", got["open"])

    async def test_the_parts_of_a_second_line_stay_apart_in_the_card(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add(Payment(id=7, user_id=2, amount=90_000, method="card", status="pending", is_wallet_topup=True))
            await session.commit()

        def steps(page: Page) -> dict:
            page.locator("section[aria-label='آخرین پرداخت‌ها'] tbody tr").first.click()
            return page.evaluate(CARD)["facts"]

        facts = await asyncio.to_thread(_drive, await self.page("/dashboard"), steps)
        self.assertIn("پرداخت ۷ · شارژ کیف", facts.values())

    async def test_no_two_parts_of_a_row_lie_over_each_other(self) -> None:
        for path in ("/gift-codes", "/finance?tab=orders", "/plans"):
            html = await self.page(path)
            for width in (320, 820, 1280):
                with self.subTest(path=path, width=width):
                    self.assertEqual(await asyncio.to_thread(_drive, html, lambda page: page.evaluate(OVERLAP), width), 0)

    async def test_a_receipt_shows_its_photo_and_both_answers_and_its_place_in_the_queue(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([Payment(id=n, user_id=2, amount=1000 * n, method="card", status="pending", receipt_file_id=f"AgAC{n}",
                                     is_wallet_topup=True) for n in (1, 2)])
            await session.commit()

        def steps(page: Page) -> dict:
            page.locator("tbody tr").first.click()
            foot = page.locator("#modal-item-card .ds-foot button")
            got = {"title": page.locator("#item-card-title").inner_text(), "foot": [text.strip() for text in foot.all_inner_texts()],
                   "photo": page.locator(".card-photo img").get_attribute("src")}
            page.locator("#modal-item-card [data-modal-close]").last.click()
            page.locator("tbody tr").nth(1).click()
            return {**got, "again": page.locator("#modal-item-card .ds-foot").count(), "second": page.locator("#item-card-title").inner_text(),
                    "approve": page.locator("#modal-item-card form").get_attribute("action")}

        got = await asyncio.to_thread(_drive, await self.page("/finance?tab=waiting"), steps)
        self.assertEqual((got["title"], got["second"]), ("رسید ۱ از ۲", "رسید ۲ از ۲"))
        self.assertEqual(got["foot"], ["تأیید", "رد"])
        self.assertEqual(got["photo"], "/payments/1/receipt?n=0")
        self.assertEqual((got["again"], got["approve"]), (1, "/payments/2/approve"), "one pair of answers, of the open receipt")
