"""The «رد رسید» dialog in Chromium: opens for the tapped row, needs a reason, shows the customer's text."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Payment
from tests.test_ui_polish_browser_e2e import MOBILE, _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

pytest.importorskip("playwright")


class RejectDialogTests(RoutesHarness):
    async def test_a_reason_is_needed_and_is_sent_for_the_tapped_receipt(self) -> None:
        async with AsyncSession(bind=self.engine) as session:
            session.add(BotUser(id=7, telegram_id=107, referral_code="c", role="user", full_name="مشتری"))
            await session.flush()
            session.add(Payment(id=61, user_id=7, amount=50_000, method="card", status="pending", is_wallet_topup=True))
            await session.commit()
        response = await self.call(OWNER_SESSION, "GET", "/finance?tab=payments")
        self.assertEqual(response.status_code, 200)
        await asyncio.to_thread(self.check, response.text)

    def check(self, html: str) -> None:
        from playwright.sync_api import sync_playwright

        pages = _Pages({"/finance": html})
        pages.start()
        self.addCleanup(pages.stop)
        with sync_playwright() as playwright:
            browser = _launch(playwright)
            page = browser.new_page(viewport=MOBILE)
            sent: list[tuple[str, str]] = []
            page.route("**/payments/61/reject", lambda route: (
                sent.append((route.request.method, route.request.post_data or "")), route.fulfill(body="ok"),
            ))
            page.goto(f"http://127.0.0.1:{pages.port}/finance")
            page.evaluate("document.querySelector('[data-receipt-reject-open]').click()")
            dialog = page.locator("#modal-receipt-reject")
            dialog.wait_for(state="visible")
            self.assertIn("50,000", dialog.locator("[data-reject-summary]").inner_text().translate(
                str.maketrans("۰۱۲۳۴۵۶۷۸۹٬", "0123456789,")
            ))
            dialog.locator("button[type=submit]").click()
            self.assertTrue(dialog.locator("[data-reject-missing]").is_visible())
            self.assertEqual(sent, [], "nothing is sent without a reason")
            dialog.locator('[data-value="s.fake"]').click()
            self.assertTrue(dialog.locator("[data-reject-serious]").is_visible())
            dialog.locator('[data-value="s.unreadable"]').click()
            self.assertFalse(dialog.locator("[data-reject-serious]").is_visible())
            self.assertIn("ناخوانا", dialog.locator("[data-reject-text]").inner_text())
            with page.expect_request("**/payments/61/reject"):
                dialog.locator("button[type=submit]").click()
            page.wait_for_load_state()
            self.assertEqual(sent[0][0], "POST")
            self.assertIn("reason=s.unreadable", sent[0][1])
            browser.close()
