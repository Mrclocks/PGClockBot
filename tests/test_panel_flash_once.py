"""Page flashes must render once in base.html above the title, not again under it."""

from __future__ import annotations

import unittest
from types import SimpleNamespace


from tests.test_billing_pages_design import OWNER, SHOP, L1, page
from app.services.cashback_rules import CashbackSettings
from app.services.representative_rights import CreationState


class PageFlashOnceTests(unittest.TestCase):
    def test_cashback_render_shows_a_single_ok_flash(self):
        html = page(
            "cashback.html",
            "/cashback",
            OWNER,
            flash_ok="تنظیمات کش‌بک ذخیره شد",
            rules=[],
            settings=CashbackSettings(True, "best", 24, 0),
            budget_used=0,
            marketing_sections=(),
        )
        self.assertEqual(html.count('<div class="flash ok">'), 1)
        self.assertIn("تنظیمات کش‌بک ذخیره شد", html)

    def test_my_finance_render_shows_a_single_ok_flash(self):
        usage = SimpleNamespace(limit=0, used=0, available=0, percent=0)
        credit = SimpleNamespace(usage=usage, status="active")
        html = page(
            "my_finance.html",
            "/my-subscription/wallet",
            SHOP,
            flash_ok="ذخیره شد",
            tab="wallet",
            owner=SimpleNamespace(wallet_balance=0),
            credit=credit,
            options={"methods": []},
            recent=[],
            statements=[],
            charges=[],
            next_before=None,
            topup=None,
        )
        self.assertEqual(html.count('<div class="flash ok">'), 1)

    def test_sub_representatives_render_shows_a_single_ok_flash(self):
        html = page(
            "sub_representatives.html",
            "/resellers",
            L1,
            flash_ok="ذخیره شد",
            children=[],
            q="",
            creation=CreationState(0, 0, "پلن شما زیرمجموعه ندارد"),
            package=None,
        )
        self.assertEqual(html.count('<div class="flash ok">'), 1)


if __name__ == "__main__":
    unittest.main()
