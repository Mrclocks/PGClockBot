"""The package's «may create sub-representatives»: whom it reaches, how many, and until when an earlier right stays."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from app.db.models import BotUser, ResellerApplication, ResellerPlan, ResellerProfile
from app.services.package_children import parse_children_limit
from app.services.pg_admin_subscription import _move_profile_to_plan, put_profile_back
from app.services.representative_creation import ChildProvisionError
from app.services.representative_rights import creation_state, keepers, may_create_children
from app.services.reseller_package import package_overview
from app.services.reseller_plan_payg import PlanFlag, PlanNumber, set_plan_number, toggle_plan_flag
from app.services.resellers import approve_application, format_reseller_plan_apply_detail, provision_existing_pg_admin, provision_reseller
from tests.postgres_support import scoped_sync_engine
from tests.test_representative_creation import CreationCase
from tests.test_reseller_package import BRONZE, SILVER, TINY, ResellerPackageTestCase
from tests.test_update_owner_only import OWNER_SESSION
from tests.test_web_reseller_plans import FIXED_PLAN, VOLUME_PACK, ResellerPlanFormCase

PANEL_URL = "https://panel"
PASSWORD = "Str0ng!Pass#77Word"


def package(*, children: bool, **fields) -> ResellerPlan:
    values = {
        "name": "p", "price": 1, "plan_kind": "subscription", "billing_mode": "fixed", "duration_days": 30,
        "included_gb": 5, "included_users": 5, "pg_group_ids": "1", "is_active": True, **fields,
    }
    return ResellerPlan(can_create_children=children, **values)


class NewShopTests(CreationCase):
    async def user_and(self, session, plan: ResellerPlan | None, telegram_id: int = 77) -> BotUser:
        user = BotUser(telegram_id=telegram_id, referral_code=f"r{telegram_id}", role="user")
        session.add_all([user, *([plan] if plan is not None else [])])
        await session.commit()
        return user

    async def test_a_new_shop_has_what_its_package_says(self) -> None:
        for number, (in_plan, expected) in enumerate(((True, True), (False, False), (None, False))):
            async with self.Session() as session:
                plan = None if in_plan is None else package(children=in_plan)
                user = await self.user_and(session, plan, 100 + number)
                made = await provision_reseller(session, user=user, plan=plan, panel_base_url=PANEL_URL)
                with self.subTest(in_plan=in_plan):
                    self.assertIs(await may_create_children(session, made["profile"]), expected)
                    self.assertFalse(made["profile"].can_create_children)

    async def test_a_package_that_also_charges_per_user_never_gives_it(self) -> None:
        for number, (basis, expected) in enumerate((("user_traffic", False), ("user", False), ("traffic", True))):
            async with self.Session() as session:
                plan = package(children=True, billing_mode="payg", payg_basis=basis, price_per_gb=1000, payg_user_price=500)
                user = await self.user_and(session, plan, 200 + number)
                made = await provision_reseller(session, user=user, plan=plan, panel_base_url=PANEL_URL)
                self.assertIs(await may_create_children(session, made["profile"]), expected, basis)

    async def test_an_approved_purchase_follows_the_package(self) -> None:
        async with self.Session() as session:
            plan = package(children=True, price=0)
            user = await self.user_and(session, plan)
            application = ResellerApplication(user_id=user.id, plan_id=plan.id, status="awaiting_approval")
            session.add(application)
            await session.commit()
            made = await approve_application(session, application, reviewer_tg=1, panel_base_url=PANEL_URL)
            self.assertTrue(await may_create_children(session, made["profile"]))

    async def test_changing_a_package_reaches_the_shops_it_already_made(self) -> None:
        async with self.Session() as session:
            plan = package(children=False)
            user = await self.user_and(session, plan)
            profile = (await provision_reseller(session, user=user, plan=plan, panel_base_url=PANEL_URL))["profile"]
            for expected in (True, False):
                await toggle_plan_flag(session, plan.id, PlanFlag.CHILDREN)
                self.assertIs(await may_create_children(session, profile), expected)

    async def test_an_admin_made_a_shop_gets_the_right_of_its_new_package(self) -> None:
        self.panel.add("solo", gb=20)
        for name in ("solo", "rep"):  # «rep» was a shop before and had the right without a package.
            async with self.Session() as session:
                plan = package(children=name == "solo", name=name)
                session.add(plan)
                await session.commit()
                profile, _hint, error = await provision_existing_pg_admin(
                    session, pg_username=name, web_username=name, password=PASSWORD, plan_id=plan.id,
                )
                self.assertIsNone(error)
                self.assertIs(await may_create_children(session, profile), name == "solo")


class LimitTests(CreationCase):
    async def on_package(self, **fields: object) -> int:
        async with self.Session() as session:
            plan = package(**{"children": True, **fields})
            session.add(plan)
            await session.flush()
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            profile.plan_id, profile.can_create_children = plan.id, False
            await session.commit()
            return int(plan.id)

    async def test_the_last_place_goes_to_one_of_two_at_once_and_a_repeat_is_not_refused(self) -> None:
        await self.on_package(max_children=1)
        done = await asyncio.gather(self.create(name="one", key="a"), self.create(name="two", key="b"), return_exceptions=True)
        made = [r for r in done if not isinstance(r, Exception)]
        refused = [r for r in done if isinstance(r, ChildProvisionError)]
        self.assertEqual((len(made), len(refused)), (1, 1), done)
        self.assertIn("۱ زیرمجموعه", refused[0].message)
        name, key = ("one", "a") if made[0].pg_username == "one" else ("two", "b")
        self.assertFalse((await self.create(name=name, key=key)).created)
        async with self.Session() as session:
            state = await creation_state(session, self.parent.principal_id)
        self.assertEqual((state.made, state.limit, bool(state.refusal)), (1, 1, True))

    async def test_a_higher_or_no_limit_opens_it_again(self) -> None:
        plan_id = await self.on_package(max_children=1)
        await self.create(name="one", key="a")
        for limit, refused in ((1, True), (2, False), (0, False)):
            async with self.Session() as session:
                await set_plan_number(session, plan_id, PlanNumber.MAX_CHILDREN, limit)
                self.assertIs((await creation_state(session, self.parent.principal_id)).refusal is not None, refused, limit)

    async def test_whoever_had_it_before_keeps_it_until_the_package_changes_or_the_owner_closes_it(self) -> None:
        plan_id = await self.on_package(children=False)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            profile.can_create_children = True
            await session.commit()
            self.assertTrue(await may_create_children(session, profile))
            self.assertEqual([k.username for k in await keepers(session)], ["rep"])
            await toggle_plan_flag(session, plan_id, PlanFlag.CHILDREN)
            self.assertEqual(await keepers(session), [])
            await toggle_plan_flag(session, plan_id, PlanFlag.CHILDREN)
            await session.refresh(profile)
            self.assertFalse(await may_create_children(session, profile))

    def test_a_typed_limit_is_checked(self) -> None:
        self.assertEqual([parse_children_limit(v) for v in ("", "۵", "0", None)], [0, 5, 0, 0])
        for bad in ("-1", "abc", "1.5", "99999999999"):
            with self.assertRaises(ValueError):
                parse_children_limit(bad)


class PackageTextTests(unittest.TestCase):
    def test_a_buyer_sees_the_right_only_where_it_works(self) -> None:
        per_user = {"billing_mode": "payg", "payg_basis": "user", "payg_user_price": 5}
        for plan, shown in ((package(children=True), True), (package(children=False), False), (package(children=True, **per_user), False)):
            self.assertEqual("ساخت زیرمجموعه" in format_reseller_plan_apply_detail(plan, currency="تومان"), shown)


class PackageMoveTests(ResellerPackageTestCase):
    async def keep_right(self) -> None:
        (await self.profile()).can_create_children = True
        await self.session.commit()

    async def may(self) -> bool:
        self.session.expire_all()
        return await may_create_children(self.session, await self.profile())

    async def test_moving_gives_what_the_new_package_says(self) -> None:
        (await self.session.get(ResellerPlan, SILVER)).can_create_children = True
        await self.session.commit()
        overview = await package_overview(self.session, await self.profile())
        self.assertEqual({int(c.plan.id): c.lets_children for c in overview.choices}[SILVER], True)
        await self.renew(SILVER)
        self.assertTrue(await self.may())

    async def test_renewing_the_same_package_keeps_an_earlier_right(self) -> None:
        await self.keep_right()
        await self.renew(BRONZE)
        self.assertTrue(await self.may())

    async def test_a_move_ends_an_earlier_right(self) -> None:
        await self.keep_right()
        self.admin = {"total_users": 1, "used_traffic": 0}
        await self.renew(TINY)
        self.assertFalse(await self.may())

    async def test_a_move_the_panel_refuses_puts_the_right_back(self) -> None:
        await self.keep_right()
        before = await _move_profile_to_plan(self.session, "shop1", SILVER)
        await self.session.commit()
        self.assertFalse(await self.may())
        await put_profile_back(self.session, "shop1", before)
        await self.session.commit()
        self.assertTrue(await self.may())
        self.assertEqual((await self.profile()).plan_id, BRONZE)


class WebFormTests(ResellerPlanFormCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # The owner's live panel right has its own tests.
        patcher = patch("app.services.representative_unification.assert_staff_can_manage_representatives")
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_plan_form_stores_the_switch_and_an_older_page_keeps_it(self) -> None:
        shown = {"children_right_shown": "1", "max_children": "7"}
        for name, form, expected in (
            ("on", {**shown, "can_create_children": "1"}, True), ("off", shown, False), ("old page", {}, False),
        ):
            await self.submit("/resellers/plans", {**FIXED_PLAN, "name": name, **form})
            self.assertIs((await self.plan_named(name)).can_create_children, expected, name)
        form = {**FIXED_PLAN, "name": "Gold"}
        for sent, expected in (({}, False), ({**shown, "can_create_children": "1"}, True), ({}, True), (shown, False)):
            await self.submit("/resellers/plans/31/edit", {**form, **sent})
            self.assertIs((await self.plan_named("Gold")).can_create_children, expected, sent)
        self.assertEqual((await self.plan_named("Gold")).max_children, 7)
        await self.submit("/resellers/plans/31/edit", {**form, **shown, "can_create_children": "1", "max_children": "-3"})
        self.assertFalse((await self.plan_named("Gold")).can_create_children, "a bad number saves nothing")

    async def test_a_pack_never_carries_it(self) -> None:
        on = {"children_right_shown": "1", "can_create_children": "1"}
        await self.submit("/resellers/plans/31/edit", {**FIXED_PLAN, "name": "Gold", **on})
        await self.submit("/resellers/plans/31/edit", {**VOLUME_PACK, "name": "Gold", **on})
        self.assertFalse((await self.plan_named("Gold")).can_create_children)

    async def test_only_the_plan_forms_ask_for_it(self) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=9, telegram_id=909, referral_code="r9", role="user"))
            await session.commit()
        for path, asked in (("/resellers/plans/31/edit", True), ("/plans", True), ("/resellers", False), ("/users/9/edit?fragment=1", False)):
            page = await self.call(OWNER_SESSION, "GET", path)
            self.assertEqual(page.status_code, 200)
            self.assertIs('name="max_children"' in page.text, asked, path)
            self.assertNotIn('name="children_right"', page.text, path)

    async def test_the_bot_switch_refuses_a_package_that_charges_per_user(self) -> None:
        async with self.Session() as session:
            metered = package(children=False, billing_mode="payg", payg_basis="user", payg_user_price=900)
            session.add(metered)
            await session.commit()
            plan_id = metered.id
            with self.assertRaises(ValueError):
                await toggle_plan_flag(session, plan_id, PlanFlag.CHILDREN)
            self.assertTrue((await toggle_plan_flag(session, 31, PlanFlag.CHILDREN)).can_create_children)
            self.assertFalse((await toggle_plan_flag(session, 31, PlanFlag.CHILDREN)).can_create_children)


class MigrationTests(unittest.TestCase):
    def test_earlier_packages_get_no_right_and_it_runs_twice(self) -> None:
        self.run_both_ways("0197_plan_children_right", "can_create_children", False)

    def test_earlier_packages_get_no_limit_and_it_runs_twice(self) -> None:
        self.run_both_ways("0215_plan_max_children", "max_children", 0)

    def run_both_ways(self, name: str, column: str, value: object) -> None:
        path = Path(__file__).resolve().parents[1] / f"alembic/versions/{name}.py"
        spec = importlib.util.spec_from_file_location(name, path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE reseller_plans (id integer primary key)"))
                conn.execute(text("INSERT INTO reseller_plans VALUES (1)"))
                with Operations.context(MigrationContext.configure(conn)):
                    migration.upgrade()
                    migration.upgrade()
                    self.assertEqual(conn.execute(text(f"SELECT id, {column} FROM reseller_plans")).all(), [(1, value)])
                    migration.downgrade()
                    migration.downgrade()
                self.assertEqual([c["name"] for c in inspect(conn).get_columns("reseller_plans")], ["id"])
                self.assertEqual(conn.execute(text("SELECT count(*) FROM reseller_plans")).scalar_one(), 1)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
