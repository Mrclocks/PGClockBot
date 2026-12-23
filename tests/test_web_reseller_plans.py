"""The web panel's reseller plan form: what the server accepts, refuses and strips."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import ResellerPlan
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

GROUP_REQUIRED = "حداقل یک گروه پاسارگارد الزامی است"
FIXED_PLAN = {"name": "Std", "price": "900000", "billing_mode": "fixed", "group_3": "3", "pg_role_id": "7"}
PAYG_PLAN = {**FIXED_PLAN, "name": "Metered", "billing_mode": "payg", "price_per_gb": "500"}
EXTRAS = {"allow_buy_extra": "1", "extra_gb_price": "5000", "extra_user_price": "7000"}
SUBSCRIPTION_ONLY = {**EXTRAS, "create_pg_admin": "1", "share_pg_panel_url": "1", "price_per_gb": "500"}
VOLUME_PACK = {
    "name": "Pack", "price": "50000", "plan_kind": "addon_volume", "addon_gb": "20",
    "billing_mode": "payg", "group_3": "3", "pg_role_id": "7", **SUBSCRIPTION_ONLY,
}


class ResellerPlanFormCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(ResellerPlan(
                id=31, name="Gold", price=1000, plan_kind="subscription", billing_mode="fixed",
                pg_group_ids="3", pg_role_id=7, is_active=True,
            ))
            await session.commit()

    async def submit(self, path: str, form: dict[str, str], *, session: dict = OWNER_SESSION) -> httpx.Response:
        cookie = f"session={self.signer.dumps(session)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, data=form, headers=headers)

    async def plan_named(self, name: str) -> ResellerPlan | None:
        async with self.Session() as session:
            return await session.scalar(select(ResellerPlan).where(ResellerPlan.name == name))

    async def plan_count(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(ResellerPlan)))

    def assert_refused_with(self, response: httpx.Response, message: str) -> None:
        self.assertEqual(response.status_code, 303)
        self.assertIn(message, unquote(response.headers["location"]))


class CreateResellerPlanTests(ResellerPlanFormCase):
    async def test_a_plan_without_a_panel_group_is_refused_and_not_saved(self) -> None:
        form = {key: value for key, value in FIXED_PLAN.items() if key != "group_3"}
        self.assert_refused_with(await self.submit("/resellers/plans", form), GROUP_REQUIRED)
        self.assertEqual(await self.plan_count(), 1)

    async def test_a_plan_starts_with_the_ready_made_role_and_no_login_to_the_panel(self) -> None:
        await self.submit("/resellers/plans", {**FIXED_PLAN, "pg_role_id": "ready", "allow_pg_panel_access": "1"})
        plan = await self.plan_named("Std")
        self.assertEqual((plan.pg_role_id, plan.allow_pg_panel_access, plan.pg_login_allowed), (None, True, False))

    async def test_a_plan_may_let_its_representatives_sign_in_to_the_panel(self) -> None:
        form = {**FIXED_PLAN, "allow_pg_panel_access": "1", "pg_login_allowed": "1"}
        await self.submit("/resellers/plans", form)
        self.assertTrue((await self.plan_named("Std")).pg_login_allowed)

    async def test_a_new_plan_is_limited_to_its_groups_by_its_switch(self) -> None:
        for name, form, expected in (
            ("on", {"limit_to_groups": "1"}, True), ("off", {}, False),
            ("pack", {"limit_to_groups": "1", "plan_kind": "addon_volume", "addon_gb": "5"}, False),
        ):
            await self.submit("/resellers/plans", {**FIXED_PLAN, "name": name, **form})
            self.assertIs((await self.plan_named(name)).limit_to_groups, expected, name)

    async def test_a_payg_plan_drops_the_extra_purchase_fields_sent_with_it(self) -> None:
        await self.submit("/resellers/plans", {**PAYG_PLAN, **EXTRAS})
        plan = await self.plan_named("Metered")
        self.assertEqual((plan.billing_mode, plan.price_per_gb, plan.pg_group_ids, plan.pg_role_id),
                         ("payg", 500, "3", 7))
        self.assertEqual((plan.allow_buy_extra, plan.extra_gb_price, plan.extra_user_price), (False, 0, 0))

    async def test_a_fixed_plan_with_extra_purchases_renews_from_its_capacity(self) -> None:
        await self.submit("/resellers/plans", {**FIXED_PLAN, **EXTRAS, "renew_pricing_mode": "fixed"})
        plan = await self.plan_named("Std")
        self.assertEqual((plan.allow_buy_extra, plan.extra_gb_price, plan.extra_user_price), (True, 5000, 7000))
        self.assertEqual(plan.renew_pricing_mode, "from_capacity")

    async def test_a_shop_cannot_create_reseller_plans(self) -> None:
        response = await self.submit("/resellers/plans", FIXED_PLAN, session=SHOP_SESSION)
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(await self.plan_count(), 1)


class AddonPackTests(ResellerPlanFormCase):
    def assert_capacity_only(self, plan: ResellerPlan) -> None:
        self.assertEqual(
            (plan.billing_mode, plan.price_per_gb, plan.pg_group_ids, plan.pg_role_id),
            ("fixed", 0, None, None),
        )
        self.assertEqual((plan.allow_buy_extra, plan.extra_gb_price, plan.extra_user_price), (False, 0, 0))
        self.assertFalse(plan.create_pg_admin)
        self.assertFalse(plan.share_pg_panel_url)

    async def test_a_new_pack_keeps_only_its_capacity(self) -> None:
        await self.submit("/resellers/plans", VOLUME_PACK)
        plan = await self.plan_named("Pack")
        self.assertEqual((plan.plan_kind, plan.addon_gb, plan.price), ("addon_volume", 20, 50000))
        self.assert_capacity_only(plan)

    async def test_turning_a_plan_into_a_pack_drops_its_subscription_settings(self) -> None:
        await self.submit("/resellers/plans/31/edit", {**VOLUME_PACK, "name": "Gold", "price": "1000"})
        plan = await self.plan_named("Gold")
        self.assertEqual(plan.plan_kind, "addon_volume")
        self.assert_capacity_only(plan)

    async def test_the_plans_page_lists_packs_apart_from_subscriptions(self) -> None:
        await self.submit("/resellers/plans", VOLUME_PACK)
        response = await self.call(OWNER_SESSION, "GET", "/plans")
        self.assertEqual(response.status_code, 200)
        page = response.text
        packs = page.index('id="reseller-plans-addons"')
        self.assertGreater(page.index("Pack", packs), packs)
        self.assertLess(page.index("Gold"), packs)


class EditResellerPlanTests(ResellerPlanFormCase):
    async def test_an_earlier_plan_is_limited_only_when_the_owner_turns_it_on(self) -> None:
        page = (await self.call(OWNER_SESSION, "GET", "/resellers/plans/31/edit")).text
        self.assertIn('name="limit_to_groups"', page)
        form = {**FIXED_PLAN, "name": "Gold"}
        shown = {"group_limit_shown": "1"}
        # A page opened before the switch existed keeps the stored value, off and on alike.
        for sent, expected in (({}, False), (shown, False), ({**shown, "limit_to_groups": "1"}, True), ({}, True), (shown, False)):
            await self.submit("/resellers/plans/31/edit", {**form, **sent})
            self.assertIs((await self.plan_named("Gold")).limit_to_groups, expected, sent)

    async def test_an_edit_without_a_group_changes_nothing(self) -> None:
        form = {key: value for key, value in FIXED_PLAN.items() if key != "group_3"}
        response = await self.submit("/resellers/plans/31/edit", {**form, "name": "Renamed"})
        self.assert_refused_with(response, GROUP_REQUIRED)
        self.assertIsNone(await self.plan_named("Renamed"))
        plan = await self.plan_named("Gold")
        self.assertEqual((plan.pg_group_ids, plan.pg_role_id), ("3", 7))

    async def test_an_earlier_plan_keeps_its_role_and_login_unless_the_owner_changes_them(self) -> None:
        # The role list was unreadable, and the page was opened before the login switch existed.
        form = {**FIXED_PLAN, "name": "Gold", "pg_role_id": "", "allow_pg_panel_access": "1"}
        await self.submit("/resellers/plans/31/edit", form)
        plan = await self.plan_named("Gold")
        self.assertEqual((plan.pg_role_id, plan.pg_login_allowed), (7, True))
        await self.submit("/resellers/plans/31/edit", {**form, "pg_role_id": "ready", "pg_login_shown": "1"})
        plan = await self.plan_named("Gold")
        self.assertEqual((plan.pg_role_id, plan.pg_login_allowed, plan.allow_pg_panel_access), (None, False, True))

    async def test_switching_to_payg_drops_the_extra_purchase_fields(self) -> None:
        await self.submit("/resellers/plans/31/edit", {**PAYG_PLAN, **EXTRAS, "name": "Gold", "is_active": "1"})
        plan = await self.plan_named("Gold")
        self.assertEqual(plan.billing_mode, "payg")
        self.assertEqual((plan.allow_buy_extra, plan.extra_gb_price, plan.extra_user_price), (False, 0, 0))

    async def test_a_saved_edit_keeps_the_chosen_groups_and_role(self) -> None:
        form = {**FIXED_PLAN, "name": "Gold", "group_3": "", "group_4": "4", "group_5": "5", "pg_role_id": "8"}
        await self.submit("/resellers/plans/31/edit", form)
        plan = await self.plan_named("Gold")
        self.assertEqual((plan.pg_group_ids, plan.pg_role_id), ("4,5", 8))


class PlansPageFailureTests(ResellerPlanFormCase):
    async def test_a_failed_shop_plan_list_shows_a_safe_notice_not_the_error(self) -> None:
        failure = AsyncMock(side_effect=RuntimeError("column reseller_plans.secret_detail does not exist"))
        with patch("app.services.resellers.list_reseller_plans", failure):
            response = await self.call(OWNER_SESSION, "GET", "/plans")
        self.assertEqual(response.status_code, 200)
        self.assertIn("بارگذاری پلن‌های نمایندگی ناموفق بود", response.text)
        self.assertNotIn("secret_detail", response.text)
