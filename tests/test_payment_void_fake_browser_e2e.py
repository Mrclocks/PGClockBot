"""The void dialog in Chromium: «رسید جعلی بود» is offered only where the customer sent a photo."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Payment
from tests.test_ui_polish_browser_e2e import MOBILE, _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

pytest.importorskip("playwright")
PHOTO, REFERENCE = 71, 72


class VoidDialogTests(RoutesHarness):
    async def test_the_fake_switch_follows_the_payment(self) -> None:
        async with AsyncSession(bind=self.engine) as session:
            session.add(BotUser(id=7, telegram_id=107, referral_code="c", role="user", full_name="مشتری"))
            await session.flush()
            session.add_all([
                Payment(id=number, user_id=7, amount=50_000, method="card", status="approved", is_wallet_topup=True,
                        receipt_file_id=receipt)
                for number, receipt in ((PHOTO, "photo"), (REFERENCE, "card_auto:cardpay:5"))
            ])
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
            page.goto(f"http://127.0.0.1:{pages.port}/finance")
            for number, offered in ((PHOTO, True), (REFERENCE, False), (PHOTO, True)):
                page.evaluate(f"document.querySelector('[data-payment-void-open=\"{number}\"]').click()")
                page.locator("#modal-payment-void").wait_for(state="visible")
                self.assertEqual(page.locator("#payment-void-fake-field").is_visible(), offered, number)
            browser.close()
