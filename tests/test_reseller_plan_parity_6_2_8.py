"""v6.2.8 — PAYG no buy-extra; addon packs no naming/groups; bot+web+API parity."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services.billing import BILLING_MODE_PAYG
from app.services.reseller_capacity import plan_allows_buy_extra


class PlanAllowsBuyExtraParityTests(unittest.TestCase):
    def test_fixed_subscription_with_flag(self):
        plan = SimpleNamespace(
            allow_buy_extra=True,
            billing_mode="fixed",
            plan_kind="subscription",
        )
        self.assertTrue(plan_allows_buy_extra(plan))

    def test_payg_never_allows(self):
        plan = SimpleNamespace(
            allow_buy_extra=True,
            billing_mode=BILLING_MODE_PAYG,
            plan_kind="subscription",
        )
        self.assertFalse(plan_allows_buy_extra(plan))

    def test_addon_never_allows(self):
        for kind in ("addon_volume", "addon_users"):
            plan = SimpleNamespace(
                allow_buy_extra=True,
                billing_mode="fixed",
                plan_kind=kind,
            )
            self.assertFalse(plan_allows_buy_extra(plan))

    def test_flag_off(self):
        plan = SimpleNamespace(
            allow_buy_extra=False,
            billing_mode="fixed",
            plan_kind="subscription",
        )
        self.assertFalse(plan_allows_buy_extra(plan))


class ResellerMenuBuyExtraTests(unittest.TestCase):
    def test_fixed_shows_buy_extra_payg_hides(self):
        from app.bot.keyboards import _reseller_submenu_entries

        fixed_plan = MagicMock(
            allow_buy_extra=True,
            billing_mode="fixed",
            plan_kind="subscription",
        )
        profile = MagicMock(billing_mode="fixed", plan=fixed_plan)
        with patch("app.services.authz.shop_feature_allowed", return_value=True):
            labels = [t for _, t in _reseller_submenu_entries(profile)]
        self.assertIn("📦 بسته‌های حجم/کاربر", labels)
        self.assertNotIn("📦 خرید حجم اضافه", labels)

        payg_plan = MagicMock(
            allow_buy_extra=True,
            billing_mode=BILLING_MODE_PAYG,
            plan_kind="subscription",
        )
        profile.plan = payg_plan
        profile.billing_mode = BILLING_MODE_PAYG
        with patch("app.services.authz.shop_feature_allowed", return_value=True):
            labels2 = [t for _, t in _reseller_submenu_entries(profile)]
        self.assertNotIn("📦 خرید حجم اضافه", labels2)
        self.assertNotIn("👤 خرید کاربر اضافه", labels2)
        self.assertIn("📦 بسته‌های حجم/کاربر", labels2)


class FormatAddonDetailTests(unittest.TestCase):
    def test_subscription_detail_names_its_groups_and_role(self):
        from app.services.resellers import format_reseller_plan_apply_detail

        plan = SimpleNamespace(
            name="اشتراک", description="", plan_kind="subscription", billing_mode="fixed",
            price=50_000, addon_gb=0, addon_users=0, pg_group_ids="1,2", pg_role_id=9,
        )
        text = format_reseller_plan_apply_detail(plan, currency="تومان")
        self.assertIn("گروه\u200cهای پاسارگارد", text)
        self.assertIn("نقش پاسارگارد", text)

    def test_addon_detail_omits_groups_role(self):
        from app.services.resellers import format_reseller_plan_apply_detail

        plan = SimpleNamespace(
            name="بسته ۲۰ گیگ",
            description="تست",
            plan_kind="addon_volume",
            billing_mode="fixed",
            price=50_000,
            addon_gb=20,
            addon_users=0,
            pg_group_ids="1,2",
            pg_role_id=9,
        )
        text = format_reseller_plan_apply_detail(plan, currency="تومان")
        self.assertIn("بسته حجم", text)
        self.assertIn("+20 گیگ", text)
        self.assertIn("نام‌گذاری سرویس", text)
        self.assertNotIn("گروه‌های پاسارگارد", text)
        self.assertNotIn("نقش پاسارگارد", text)


if __name__ == "__main__":
    unittest.main()
