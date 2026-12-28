"""v4.0.9 — reseller apply: choose fixed vs PAYG first, then type-specific plans."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


class ListActiveFilterTests(unittest.TestCase):
    def test_list_active_accepts_billing_mode(self):
        src = (ROOT / "app/services/resellers.py").read_text(encoding="utf-8")
        fn = src[
            src.find("async def list_active_reseller_plans") : src.find(
                "def normalize_reseller_billing_mode"
            )
        ]
        self.assertIn("billing_mode", fn)
        self.assertIn("ResellerPlan.billing_mode", fn)

    def test_format_detail_fixed_vs_payg(self):
        from app.services.resellers import format_reseller_plan_apply_detail

        fixed = MagicMock(
            description="پلن ثابت",
            price=10000,
            billing_mode="fixed",
            price_per_gb=0,
            pg_group_ids=None,
            allow_buy_extra=False,
        )
        body = format_reseller_plan_apply_detail(fixed, currency="تومان")
        self.assertIn("ثابت", body)
        self.assertNotIn("کمیسیون", body)
        self.assertNotIn("نرخ مصرف", body)

        payg = MagicMock(
            description="پلن مصرفی",
            price=0,
            billing_mode="payg",
            price_per_gb=2500,
            pg_group_ids="1,2",
        )
        body2 = format_reseller_plan_apply_detail(payg, currency="تومان")
        self.assertIn("مصرفی", body2)
        self.assertIn("نرخ مصرف", body2)
        self.assertIn("گروه‌های پاسارگارد", body2)
        self.assertNotIn("کمیسیون", body2)


class BotApplyFlowTests(unittest.TestCase):
    def test_mode_chooser_callbacks(self):
        src = (ROOT / "app/bot/handlers/reseller.py").read_text(encoding="utf-8")
        self.assertIn('F.data == "resapply:home"', src)
        self.assertIn('F.data.startswith("resapply:mode:")', src)
        self.assertIn("format_reseller_plan_apply_detail", src)
        # Paid path must inject FSMContext
        buy = src[src.find("async def resapply_buy") : src.find("async def resapply_buy") + 800]
        self.assertIn("state: FSMContext", buy)

    def test_apply_home_starts_with_mode_when_no_categories(self):
        from app.bot import reseller_catalog

        async def _plans(_session):
            return [MagicMock(billing_mode=mode, plan_kind="subscription", category_id=None) for mode in ("fixed", "fixed", "payg")]

        async def _run():
            with (
                patch.object(reseller_catalog, "list_active_reseller_plans", _plans),
                patch.object(reseller_catalog, "reseller_categories_for_menu", AsyncMock(return_value=[])),
            ):
                return (await reseller_catalog.apply_home(AsyncMock(), {}))[1]

        markup = asyncio.run(_run())
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("resapply:mode:fixed", callbacks)
        self.assertIn("resapply:mode:payg", callbacks)
        self.assertFalse(any(c.startswith("resapply:plan:") for c in callbacks))


class WebSplitTests(unittest.TestCase):
    def test_kind_labels_distinguish_modes(self):
        html = (ROOT / "app/web/templates/plans.html").read_text(encoding="utf-8")
        self.assertIn("پلن ثابت", html)
        self.assertNotIn("reseller-commission-field", html)
        self.assertNotIn("commission_percent", html)
        self.assertIn("reseller-price-per-gb-field", html)


if __name__ == "__main__":
    unittest.main()
