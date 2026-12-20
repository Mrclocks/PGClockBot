"""The «تمدید از دسته‌های دیگر» switch: off keeps renewals in the service's category, on lets them leave it."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from sqlalchemy import func, select

from app.db.models import BotUser, Order, Plan, PlanCategory, ResellerSetting, Setting
from app.services.orders import pay_with_wallet, renew_service_with_plan
from app.services.renewal_category import OTHER_CATEGORY_NOTICE, OTHER_CATEGORY_UNSUPPORTED, OWN_CATEGORY_ONLY
from app.services.renewal_category_settings import OTHER_CATEGORY_KEY, allows_other_category
from app.services.service_renewals import (
    PANEL_DOWN,
    PREVIEW_STALE,
    load_renewal_choices,
    other_category_terms,
    preview_renewal,
    preview_terms_match,
    renewal_offer,
    renewal_terms,
)
from app.services.usage_alerts import alert_extras
from app.services.users import clear_settings_cache
from tests.test_renewal_preview import GB, RenewalFixture

OWN, OTHER = 10, 11
# Plan ids: 1 the service's own, 2 another category with groups, 3 another with a template,
# 4 another whose groups PasarGuard picks, 5 a second plan of the own category.
GROUP_PLAN, TEMPLATE_PLAN, PANEL_GROUPS_PLAN, OWN_SECOND = 2, 3, 4, 5


def plan(
    plan_id: int, category: int | None, *, panel_groups: bool = False, template: int | None = None, groups: str = "5"
):
    return SimpleNamespace(
        id=plan_id, category_id=category, pg_panel_groups=panel_groups, pg_template_id=template, pg_group_ids=groups
    )


class SwitchValueTests(unittest.TestCase):
    def test_the_switch_is_off_unless_turned_on(self) -> None:
        self.assertFalse(allows_other_category(None))
        self.assertFalse(allows_other_category({}))
        self.assertFalse(allows_other_category({OTHER_CATEGORY_KEY: "0"}))
        self.assertTrue(allows_other_category({OTHER_CATEGORY_KEY: "1"}))


class OfferTests(unittest.TestCase):
    CURRENT = plan(1, OWN)
    PLANS = [CURRENT, plan(2, OTHER), plan(3, OTHER, template=8), plan(4, OTHER, panel_groups=True), plan(6, None)]

    def ids(self, *, other_category: bool) -> list[int]:
        return [p.id for p in renewal_offer(self.PLANS, current_plan=self.CURRENT, other_category=other_category)]

    def test_off_offers_only_the_own_category(self) -> None:
        self.assertEqual(self.ids(other_category=False), [1])

    def test_on_offers_every_category_but_plans_without_groups_of_their_own(self) -> None:
        self.assertEqual(self.ids(other_category=True), [1, 2, 3, 6])

    def test_another_categorys_plan_that_chose_no_groups_is_not_offered(self) -> None:
        offered = renewal_offer([plan(8, OTHER, groups=""), plan(9, OTHER, groups=" , ")], current_plan=self.CURRENT,
                                other_category=True)
        self.assertEqual(offered, [])

    def test_a_panel_groups_plan_of_the_own_category_stays_offered(self) -> None:
        own_panel = plan(7, OWN, panel_groups=True)
        offered = renewal_offer([own_panel], current_plan=self.CURRENT, other_category=True)
        self.assertEqual([p.id for p in offered], [7])


class PreviewTermsTests(unittest.TestCase):
    PLAN = SimpleNamespace(data_limit_gb=10, duration_days=30, carry_remaining_volume=True,
                           carry_remaining_time=True, hwid_limit=None)

    def test_own_and_other_category_terms_match_the_plan(self) -> None:
        terms = renewal_terms(self.PLAN)
        self.assertTrue(preview_terms_match(terms, self.PLAN))
        self.assertTrue(preview_terms_match(other_category_terms(terms, [5, 6]), self.PLAN))

    def test_tampered_terms_do_not_match(self) -> None:
        moved = other_category_terms(renewal_terms(self.PLAN), [5])
        for bad in (
            None, "terms", {**moved, "group_ids": []}, {**moved, "group_ids": [True]}, {**moved, "group_ids": ["5"]},
            {**moved, "carry_volume": True}, {**renewal_terms(self.PLAN), "group_ids": [5]},
        ):
            with self.subTest(bad=bad):
                self.assertFalse(preview_terms_match(bad, self.PLAN))

    def test_a_plan_edit_voids_the_preview(self) -> None:
        moved = other_category_terms(renewal_terms(self.PLAN), [5])
        edited = SimpleNamespace(**{**vars(self.PLAN), "data_limit_gb": 20})
        self.assertFalse(preview_terms_match(moved, edited))


class CategoryPanel:
    """The renewal panel of ``RenewalPG`` plus the template read another category's plan needs."""

    def __init__(self, base, *, template_error: Exception | None = None) -> None:
        self.base = base
        self.template_error = template_error
        self.template_reads = 0
        self.template_groups: list = [9, True, "x", 0]

    def __getattr__(self, name):
        return getattr(self.base, name)

    async def get_user_template(self, template_id: int) -> dict:
        self.template_reads += 1
        if self.template_error:
            raise self.template_error
        return {"id": template_id, "group_ids": self.template_groups}


class OtherCategoryRenewalTests(RenewalFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.session.add_all([PlanCategory(id=OWN, name="حجمی"), PlanCategory(id=OTHER, name="نامحدود")])
        await self.session.flush()
        self.plan.category_id = OWN
        self.session.add_all([
            Plan(id=GROUP_PLAN, name="گروهی", price=300, data_limit_gb=50, duration_days=30, category_id=OTHER,
                 pg_group_ids="5,6", is_active=True),
            Plan(id=TEMPLATE_PLAN, name="تمپلیتی", price=300, data_limit_gb=50, duration_days=30,
                 category_id=OTHER, pg_template_id=8, is_active=True),
            Plan(id=PANEL_GROUPS_PLAN, name="گروه پنل", price=300, data_limit_gb=50, duration_days=30,
                 category_id=OTHER, pg_panel_groups=True, is_active=True),
            Plan(id=OWN_SECOND, name="حجمی ۲", price=250, data_limit_gb=20, duration_days=30, category_id=OWN,
                 pg_template_id=7, is_active=True),
        ])
        await self.session.commit()
        self.panel = CategoryPanel(self.pg)
        for target in ("app.services.orders.get_pg", "app.services.pasarguard.get_pg"):
            patcher = patch(target, return_value=self.panel)
            patcher.start()
            self.patches.append(patcher)

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await super().asyncTearDown()

    async def switch_on(self) -> None:
        self.session.add(Setting(key=OTHER_CATEGORY_KEY, value="1"))
        await self.session.commit()
        clear_settings_cache()

    async def renew_onto(self, plan_id: int) -> Order:
        self.plan = await self.session.get(Plan, plan_id)
        return await self.create()

    async def orders(self) -> int:
        return int(await self.session.scalar(select(func.count(Order.id))))

    async def test_off_refuses_another_category_without_reading_the_panel(self) -> None:
        with self.assertRaisesRegex(ValueError, OWN_CATEGORY_ONLY):
            await self.renew_onto(GROUP_PLAN)
        self.assertEqual((await self.orders(), self.panel.template_reads), (0, 0))

    async def test_off_lists_only_the_own_category(self) -> None:
        choices = await load_renewal_choices(self.session, self.service)
        self.assertEqual(sorted(p.id for p in choices.options), [1, OWN_SECOND])

    async def test_on_lists_other_categories_except_panel_groups_plans(self) -> None:
        await self.switch_on()
        choices = await load_renewal_choices(self.session, self.service)
        self.assertEqual(sorted(p.id for p in choices.options), [1, GROUP_PLAN, TEMPLATE_PLAN, OWN_SECOND])
        self.assertEqual(sorted(int(c.id) for c in choices.categories), [OWN, OTHER])

    async def test_on_freezes_fresh_terms_on_the_new_plans_groups_and_delivers_them(self) -> None:
        await self.switch_on()
        order = await self.renew_onto(GROUP_PLAN)
        self.assertEqual(order.plan_id, GROUP_PLAN)
        terms = json.loads(order.renewal_snapshot)
        self.assertEqual(terms["group_ids"], [5, 6])
        self.assertEqual((terms["carry_volume"], terms["carry_time"], terms["carry_remaining"]), (False, False, False))
        self.pg.info["group_ids"] = [3]
        await pay_with_wallet(self.session, order, self.user)
        await pay_with_wallet(self.session, order, self.user)
        self.assertEqual((order.status, len(self.pg.writes)), ("delivered", 1))
        self.assertEqual(self.pg.info["group_ids"], [5, 6])
        # Nothing of the old 7 GB carries over: only the new plan's 50 GB is left.
        self.assertEqual(self.pg.info["data_limit"] - self.pg.info["used_traffic"], 50 * GB)
        await self.session.refresh(self.user)
        self.assertEqual(self.user.wallet_balance, 700)

    async def test_on_reads_a_template_plans_groups_from_the_panel(self) -> None:
        await self.switch_on()
        order = await self.renew_onto(TEMPLATE_PLAN)
        self.assertEqual(json.loads(order.renewal_snapshot)["group_ids"], [9])
        self.assertEqual(self.panel.template_reads, 1)

    async def test_a_template_read_failure_refuses_without_an_order(self) -> None:
        await self.switch_on()
        self.panel.template_error = httpx.ConnectError("down")
        with self.assertRaisesRegex(ValueError, PANEL_DOWN):
            await self.renew_onto(TEMPLATE_PLAN)
        self.assertEqual(await self.orders(), 0)

    async def test_on_still_refuses_plans_without_groups_of_their_own(self) -> None:
        await self.switch_on()
        with self.assertRaisesRegex(ValueError, OTHER_CATEGORY_UNSUPPORTED):
            await self.renew_onto(PANEL_GROUPS_PLAN)
        plan_without_groups = await self.session.get(Plan, GROUP_PLAN)
        plan_without_groups.pg_group_ids = ""
        await self.session.commit()
        with self.assertRaisesRegex(ValueError, OTHER_CATEGORY_UNSUPPORTED):
            await self.renew_onto(GROUP_PLAN)
        self.assertEqual(await self.orders(), 0)

    async def test_the_own_category_keeps_its_carry_and_groups(self) -> None:
        await self.switch_on()
        order = await self.renew_onto(OWN_SECOND)
        terms = json.loads(order.renewal_snapshot)
        self.assertNotIn("group_ids", terms)
        self.assertEqual(terms, renewal_terms(await self.session.get(Plan, OWN_SECOND)))

    async def test_the_preview_warns_first_and_its_terms_pass_the_confirm_check(self) -> None:
        await self.switch_on()
        target = await self.session.get(Plan, GROUP_PLAN)
        preview = await preview_renewal(self.session, user_id=1, service=self.service, plan=target)
        self.assertEqual(preview["warnings"][0], OTHER_CATEGORY_NOTICE)
        self.assertTrue(preview_terms_match(preview["terms"], target))
        own = await preview_renewal(self.session, user_id=1, service=self.service, plan=self.plan)
        self.assertNotIn(OTHER_CATEGORY_NOTICE, own["warnings"])

    async def pay_preview(self, target: Plan, preview: dict) -> Order:
        return await renew_service_with_plan(
            self.session, user_id=1, service=self.service, plan=target, request_key=preview["request_key"],
            expected_price=preview["price"], expected_terms=preview["terms"],
        )

    async def test_the_previewed_terms_are_the_ones_frozen_on_the_order(self) -> None:
        await self.switch_on()
        target = await self.session.get(Plan, GROUP_PLAN)
        preview = await preview_renewal(self.session, user_id=1, service=self.service, plan=target)
        order = await self.pay_preview(target, preview)
        self.assertEqual(json.loads(order.renewal_snapshot), preview["terms"])

    async def test_a_category_move_after_the_preview_refuses_the_order(self) -> None:
        await self.switch_on()
        target = await self.session.get(Plan, OWN_SECOND)
        preview = await preview_renewal(self.session, user_id=1, service=self.service, plan=target)
        self.assertTrue(preview["terms"]["carry_volume"])
        target.category_id = OTHER
        await self.session.commit()
        with self.assertRaisesRegex(ValueError, PREVIEW_STALE):
            await self.pay_preview(target, preview)
        self.assertEqual(await self.orders(), 0)

    async def test_a_template_group_change_after_the_preview_refuses_the_order(self) -> None:
        await self.switch_on()
        target = await self.session.get(Plan, TEMPLATE_PLAN)
        preview = await preview_renewal(self.session, user_id=1, service=self.service, plan=target)
        self.panel.template_groups = [4]
        with self.assertRaisesRegex(ValueError, PREVIEW_STALE):
            await self.pay_preview(target, preview)
        self.assertEqual(await self.orders(), 0)

    async def test_another_customers_service_is_refused(self) -> None:
        await self.switch_on()
        target = await self.session.get(Plan, GROUP_PLAN)
        with self.assertRaises(ValueError):
            await preview_renewal(self.session, user_id=2, service=self.service, plan=target)

    async def test_another_shops_switch_does_not_open_this_shop(self) -> None:
        self.session.add(BotUser(id=5, telegram_id=1005, referral_code="shop-five"))
        await self.session.flush()
        self.session.add(ResellerSetting(reseller_user_id=5, key=OTHER_CATEGORY_KEY, value="1"))
        await self.session.commit()
        clear_settings_cache()
        with self.assertRaisesRegex(ValueError, OWN_CATEGORY_ONLY):
            await self.renew_onto(GROUP_PLAN)

    async def test_the_platform_switch_does_not_open_a_shop(self) -> None:
        await self.switch_on()
        self.session.add(BotUser(id=5, telegram_id=1005, referral_code="shop-five"))
        await self.session.flush()
        self.session.add_all([
            Plan(id=20, name="فروشگاه حجمی", price=100, data_limit_gb=10, duration_days=30, category_id=OWN,
                 pg_template_id=7, is_active=True, owner_reseller_id=5),
            Plan(id=21, name="فروشگاه نامحدود", price=100, data_limit_gb=None, duration_days=30, category_id=OTHER,
                 pg_group_ids="5", is_active=True, owner_reseller_id=5),
        ])
        self.service.plan_id = 20
        await self.session.commit()
        choices = await load_renewal_choices(self.session, self.service, shop_id=5)
        self.assertEqual([p.id for p in choices.options], [20])

    async def test_usage_alerts_stop_offering_a_new_purchase_once_the_switch_is_on(self) -> None:
        for plan_id in (1, OWN_SECOND):
            (await self.session.get(Plan, plan_id)).is_active = False
        await self.session.commit()
        off = await alert_extras(self.session, [self.service], shop_id=None, ui={})
        self.assertEqual(off.not_renewable, {1})
        on = await alert_extras(self.session, [self.service], shop_id=None, ui={OTHER_CATEGORY_KEY: "1"})
        self.assertEqual(on.not_renewable, set())

    async def test_usage_alerts_still_warn_when_other_categories_only_sell_plans_without_groups(self) -> None:
        for plan_id in (1, OWN_SECOND, TEMPLATE_PLAN):
            (await self.session.get(Plan, plan_id)).is_active = False
        (await self.session.get(Plan, GROUP_PLAN)).pg_group_ids = ""
        await self.session.commit()
        on = await alert_extras(self.session, [self.service], shop_id=None, ui={OTHER_CATEGORY_KEY: "1"})
        self.assertEqual(on.not_renewable, {1})
        (await self.session.get(Plan, GROUP_PLAN)).pg_group_ids = "5,6"
        await self.session.commit()
        on = await alert_extras(self.session, [self.service], shop_id=None, ui={OTHER_CATEGORY_KEY: "1"})
        self.assertEqual(on.not_renewable, set())

    async def test_on_does_not_list_another_categorys_plan_without_groups(self) -> None:
        await self.switch_on()
        (await self.session.get(Plan, GROUP_PLAN)).pg_group_ids = ""
        await self.session.commit()
        choices = await load_renewal_choices(self.session, self.service)
        self.assertEqual(sorted(p.id for p in choices.options), [1, TEMPLATE_PLAN, OWN_SECOND])


if __name__ == "__main__":
    unittest.main()
