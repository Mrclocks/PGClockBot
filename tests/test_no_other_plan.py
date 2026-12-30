"""A service with no other plan: staff read why, and a button opens the place that changes it, only for who may."""

from __future__ import annotations

import unittest

from sqlalchemy import update

from app.db.models import Plan, PlanCategory, Setting
from app.services.authz import authz_from_shop_perm_list
from app.services.no_other_plan import (
    CATEGORY_CLOSED,
    NO_GROUPS,
    ONLY_IN_CATEGORY,
    ONLY_PLAN,
    NoOtherPlan,
    fix_path,
)
from app.services.users import clear_settings_cache
from tests.test_staff_plan_change import StaffChangeCase

SETTING_PAGE = "/settings?tab=service_actions#renewal-category"
CATEGORY_OPEN = "renewal_other_category"


async def leave_alone(case: StaffChangeCase, *, others_active: bool = True, groups: str | None = "4", is_open: bool = False) -> None:
    """The service's plan is the only one of its category; the others are in another one or switched off."""
    session = case.session
    session.add_all([PlanCategory(id=41, name="اقتصادی", audience="users"), PlanCategory(id=42, name="ویژه", audience="users")])
    await session.flush()
    await session.execute(update(Plan).where(Plan.id != 1).values(category_id=42, pg_group_ids=groups, is_active=others_active))
    await session.execute(update(Plan).where(Plan.id == 1).values(category_id=41))
    session.add(Setting(key=CATEGORY_OPEN, value="1" if is_open else "0"))
    await session.commit()
    session.expire_all()
    for one in (case.plan, case.service, case.user):
        await session.refresh(one)
    clear_settings_cache()


class ReasonTests(StaffChangeCase):
    async def reason(self) -> NoOtherPlan | None:
        view = await self.view()
        self.assertEqual(bool(view.plans), view.nothing is None)
        return view.nothing

    async def test_a_list_with_plans_has_no_reason(self) -> None:
        self.assertIsNone(await self.reason())

    async def test_plans_of_other_categories_name_the_setting_that_shows_them(self) -> None:
        await leave_alone(self)
        self.assertEqual(await self.reason(), CATEGORY_CLOSED)

    async def test_the_setting_that_is_named_does_show_them(self) -> None:
        await leave_alone(self, is_open=True)
        self.assertIsNone(await self.reason())

    async def test_the_setting_is_not_named_when_it_would_show_nothing(self) -> None:
        await leave_alone(self, groups=None)
        self.assertEqual(await self.reason(), ONLY_IN_CATEGORY)

    async def test_plans_without_groups_are_named_once_the_setting_is_on(self) -> None:
        await leave_alone(self, groups=None, is_open=True)
        self.assertEqual(await self.reason(), NO_GROUPS)

    async def test_switched_off_plans_are_no_choice(self) -> None:
        await leave_alone(self, others_active=False)
        self.assertEqual(await self.reason(), ONLY_PLAN)


class LinkTests(unittest.TestCase):
    def test_only_who_may_open_the_page_gets_its_link(self) -> None:
        nobody, seller = (authz_from_shop_perm_list(keys, role="reseller") for keys in ([], ["plans", "shop_settings"]))
        admin = authz_from_shop_perm_list([], role="admin")
        self.assertEqual(fix_path(CATEGORY_CLOSED, admin, shop_id=None, is_owner=True), SETTING_PAGE)
        self.assertEqual(fix_path(CATEGORY_CLOSED, admin, shop_id=None, is_owner=False), "")
        self.assertEqual(fix_path(CATEGORY_CLOSED, seller, shop_id=77, is_owner=False), f"/shop-settings{SETTING_PAGE[9:]}")
        self.assertEqual(fix_path(ONLY_PLAN, seller, shop_id=77, is_owner=False), "/plans")
        for reason in (CATEGORY_CLOSED, ONLY_PLAN):
            self.assertEqual(fix_path(reason, nobody, shop_id=77, is_owner=False), "")
