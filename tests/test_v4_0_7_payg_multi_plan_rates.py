"""v4.0.7 — multiple PAYG reseller plans with per-plan price_per_gb."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.billing import usage_price_per_gb
from app.services.shop_payg_prices import ShopPrices
from tests.api_sources import family_source
from tests.postgres_support import scoped_async_engine
from tests.test_edit_forms_design import plan as saved_plan
from tests.test_edit_forms_design import render
from tests.test_plan_modal_design import render_reseller_form

ROOT = Path(__file__).resolve().parents[1]


class PaygPlanModelTests(unittest.TestCase):
    def test_reseller_plan_has_price_per_gb_and_groups(self):
        src = (ROOT / "app/db/models.py").read_text(encoding="utf-8")
        block = src[src.find("class ResellerPlan") : src.find("class ResellerApplicationStatus")]
        self.assertIn("price_per_gb", block)
        self.assertIn("pg_group_ids", block)

    def test_alembic_0004(self):
        path = ROOT / "alembic/versions/0004_reseller_plan_payg_rates.py"
        self.assertTrue(path.is_file())
        src = path.read_text(encoding="utf-8")
        self.assertIn("price_per_gb", src)
        self.assertIn("pg_group_ids", src)
        self.assertIn("0003_reseller_plan_billing_mode", src)

class PaygPlanUiTests(unittest.TestCase):
    def test_create_modal_has_payg_rate_and_groups(self):
        html = render_reseller_form()
        self.assertIn("reseller-price-per-gb-field", html)
        self.assertIn('name="price_per_gb"', html)
        self.assertIn('id="reseller-groups"', html)
        self.assertIn("نرخ هر گیگ", html)

    def test_edit_has_payg_rate(self):
        html = render("reseller_plan_edit.html", plan=saved_plan())
        self.assertIn('name="price_per_gb"', html)
        self.assertIn('id="edit-groups"', html)
        self.assertIn('name="group_1"', html)

    def test_crud_wires_price_per_gb(self):
        src = family_source("reseller_pages")
        self.assertIn("price_per_gb", src)
        self.assertIn("sync_plan_billing_rate", src)
        self.assertIn("_parse_pg_group_ids", src)


class PaygPlanDeleteTests(unittest.IsolatedAsyncioTestCase):
    async def test_deleting_plan_removes_only_its_billing_rate(self):
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import async_sessionmaker

        import app.db.models  # noqa: F401
        from app.db import Base
        from app.db.models import ResellerBillingRate, ResellerPlan
        from app.services.plans_catalog import delete_reseller_plan

        engine = scoped_async_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessionmaker() as session:
                doomed = ResellerPlan(name="payg-a", billing_mode="payg", price_per_gb=900)
                kept = ResellerPlan(name="payg-b", billing_mode="payg", price_per_gb=700)
                session.add_all([doomed, kept])
                await session.flush()
                for plan in (doomed, kept):
                    session.add(
                        ResellerBillingRate(
                            scope_kind="plan",
                            scope_key=str(plan.id),
                            reseller_user_id=None,
                            price_per_gb=plan.price_per_gb,
                            is_active=True,
                        )
                    )
                await session.flush()
                kept_id = kept.id

                await delete_reseller_plan(session, doomed)
                await session.commit()

                remaining = (
                    await session.execute(
                        select(ResellerBillingRate.scope_key).where(
                            ResellerBillingRate.scope_kind == "plan"
                        )
                    )
                ).scalars().all()
                self.assertEqual(remaining, [str(kept_id)])
        finally:
            await engine.dispose()


class PaygRateResolveTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolve_falls_back_to_plan_price_per_gb(self):
        from app.services.billing import RateContext, resolve_price_per_gb

        plan = MagicMock()
        plan.price_per_gb = 2500

        session = AsyncMock()
        # rates query → empty
        rates_result = MagicMock()
        rates_result.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=rates_result)
        session.get = AsyncMock(return_value=plan)

        price = await resolve_price_per_gb(session, RateContext(plan_id=7, reseller_user_id=1))
        self.assertEqual(price, 2500)
        session.get.assert_awaited()

    async def test_rate_context_for_profile_includes_plan_id(self):
        from app.services.billing import rate_context_for_profile

        profile = MagicMock(user_id=9, plan_id=42)
        ctx = rate_context_for_profile(profile)
        self.assertEqual(ctx.reseller_user_id, 9)
        self.assertEqual(ctx.plan_id, 42)

    def test_usage_is_priced_by_the_shops_own_package(self):
        profile = SimpleNamespace(user_id=9, plan_id=42)
        resolve = AsyncMock(return_value=1300)
        with (
            patch("app.services.billing.shop_prices", AsyncMock(return_value=ShopPrices())),
            patch("app.services.billing.resolve_price_per_gb", resolve),
        ):
            self.assertEqual(asyncio.run(usage_price_per_gb(AsyncMock(), profile)), 1300)
        self.assertEqual((resolve.await_args.args[1].reseller_user_id, resolve.await_args.args[1].plan_id), (9, 42))


if __name__ == "__main__":
    unittest.main()
