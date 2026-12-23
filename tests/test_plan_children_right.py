"""The package's «may create sub-representatives»: whom it reaches, and who never changes because of it."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import OperationalError

from app.bot.handlers import make_reseller_plan as flow
from app.db.models import BotUser, OrgPrincipal, ResellerApplication, ResellerPlan, ResellerProfile
from app.services.new_shop_children import choice_from_form, package_lets_children
from app.services.representative_rights import may_create_children
from app.services.reseller_package import package_overview
from app.services.reseller_plan_payg import PlanFlag, toggle_plan_flag
from app.services.resellers import approve_application, format_reseller_plan_apply_detail, provision_existing_pg_admin, provision_reseller
from tests.postgres_support import scoped_sync_engine
from tests.test_bot_make_reseller_plan import FakePanel, MakeResellerPlanFlowTests, _callback
from tests.test_pg_admin_shop_grant import PANEL_ADMIN, ShopGrantCase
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

    async def test_a_new_shop_follows_its_package_unless_the_owner_chose(self) -> None:
        cases = ((True, None, True), (False, None, False), (True, False, False), (False, True, True), (None, None, False), (None, True, True))
        for number, (in_plan, chosen, expected) in enumerate(cases):
            async with self.Session() as session:
                plan = None if in_plan is None else package(children=in_plan)
                user = await self.user_and(session, plan, 100 + number)
                made = await provision_reseller(
                    session, user=user, plan=plan, panel_base_url=PANEL_URL, may_create_children=chosen,
                )
                with self.subTest(in_plan=in_plan, chosen=chosen):
                    self.assertIs(await may_create_children(session, made["profile"]), expected)
                    depth = await session.scalar(
                        select(OrgPrincipal.depth).where(OrgPrincipal.reseller_profile_id == made["profile"].id)
                    )
                    self.assertEqual(depth, 1)

    async def test_a_package_that_also_charges_per_user_never_gives_it(self) -> None:
        for number, (basis, expected) in enumerate((("user_traffic", False), ("user", False), ("traffic", True))):
            async with self.Session() as session:
                plan = package(children=True, billing_mode="payg", payg_basis=basis, price_per_gb=1000, payg_user_price=500)
                user = await self.user_and(session, plan, 200 + number)
                for chosen in (None, True):
                    made = await provision_reseller(
                        session, user=user, plan=plan, panel_base_url=PANEL_URL, may_create_children=chosen, reuse_existing=True,
                    )
                    self.assertIs(bool(made["profile"].can_create_children), expected, (basis, chosen))

    async def test_an_approved_purchase_follows_the_package(self) -> None:
        async with self.Session() as session:
            plan = package(children=True, price=0)
            user = await self.user_and(session, plan)
            application = ResellerApplication(user_id=user.id, plan_id=plan.id, status="awaiting_approval")
            session.add(application)
            await session.commit()
            made = await approve_application(session, application, reviewer_tg=1, panel_base_url=PANEL_URL)
            self.assertTrue(made["profile"].can_create_children)

    async def test_changing_a_package_or_repeating_an_approval_changes_no_shop_it_already_made(self) -> None:
        async with self.Session() as session:
            plan = package(children=False)
            user = await self.user_and(session, plan)
            profile_id = (await provision_reseller(session, user=user, plan=plan, panel_base_url=PANEL_URL))["profile"].id
            await toggle_plan_flag(session, plan.id, PlanFlag.CHILDREN)
            self.assertTrue(package_lets_children(plan))
            await provision_reseller(session, user=user, plan=plan, panel_base_url=PANEL_URL, reuse_existing=True)
            profile = await session.get(ResellerProfile, profile_id, populate_existing=True)
            self.assertFalse(profile.can_create_children)

    async def test_an_admin_made_a_shop_follows_the_package_and_an_earlier_shop_keeps_its_switch(self) -> None:
        self.panel.add("solo", gb=20)

        async def grant(name: str, chosen: bool | None = None) -> ResellerProfile:
            async with self.Session() as session:
                plan = package(children=name == "solo", name=name)
                session.add(plan)
                await session.commit()
                profile, _hint, error = await provision_existing_pg_admin(
                    session, pg_username=name, web_username=name, password=PASSWORD, plan_id=plan.id, may_create_children=chosen,
                )
                self.assertIsNone(error)
                return profile

        self.assertTrue((await grant("solo")).can_create_children)
        # «rep» was a shop before and had the right; a package without it does not take it away.
        self.assertTrue((await grant("rep")).can_create_children)
        self.assertFalse((await grant("rep", chosen=False)).can_create_children)


class PackageTextTests(unittest.TestCase):
    def test_a_buyer_sees_the_right_only_where_it_works(self) -> None:
        per_user = {"billing_mode": "payg", "payg_basis": "user", "payg_user_price": 5}
        for plan, shown in ((package(children=True), True), (package(children=False), False), (package(children=True, **per_user), False)):
            self.assertEqual("ساخت زیرنماینده" in format_reseller_plan_apply_detail(plan, currency="تومان"), shown)


class PackageMoveTests(ResellerPackageTestCase):
    async def let(self, plan_id: int) -> None:
        self.session.expire_all()
        (await self.session.get(ResellerPlan, plan_id)).can_create_children = True
        await self.session.commit()

    async def test_buying_a_package_with_the_right_turns_it_on(self) -> None:
        self.session.add(OrgPrincipal(depth=1, status="active", pg_username="shop1", reseller_profile_id=1))
        await self.let(SILVER)
        overview = await package_overview(self.session, await self.profile())
        self.assertEqual({int(c.plan.id): c.lets_children for c in overview.choices}[SILVER], True)
        await self.renew(SILVER)
        self.assertTrue((await self.profile()).can_create_children)

    async def test_renewing_the_same_package_leaves_the_owners_switch_alone(self) -> None:
        await self.let(BRONZE)
        await self.renew(BRONZE)
        self.assertFalse((await self.profile()).can_create_children)

    async def test_a_move_never_turns_it_off(self) -> None:
        (await self.profile()).can_create_children = True
        await self.session.commit()
        self.admin = {"total_users": 1, "used_traffic": 0}
        await self.renew(TINY)
        self.assertTrue((await self.profile()).can_create_children)

    async def test_a_failure_here_never_undoes_a_paid_renewal(self) -> None:
        await self.let(SILVER)
        failure = AsyncMock(side_effect=OperationalError("update", {}, Exception("gone")))
        with patch("app.services.reseller_package.grant_with_package", failure), self.assertLogs("app.services.reseller_package", "ERROR"):
            result = await self.renew(SILVER)
        self.assertTrue(result["changed"])
        self.assertEqual(((await self.profile()).plan_id, await self.debits()), (SILVER, 1))


class WebFormTests(ResellerPlanFormCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # The owner's live panel right has its own tests.
        patcher = patch("app.services.representative_unification.assert_staff_can_manage_representatives")
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_plan_form_stores_the_switch_and_an_older_page_keeps_it(self) -> None:
        shown = {"children_right_shown": "1"}
        for name, form, expected in (
            ("on", {**shown, "can_create_children": "1"}, True), ("off", shown, False), ("old page", {}, False),
        ):
            await self.submit("/resellers/plans", {**FIXED_PLAN, "name": name, **form})
            self.assertIs((await self.plan_named(name)).can_create_children, expected, name)
        form = {**FIXED_PLAN, "name": "Gold"}
        for sent, expected in (({}, False), ({**shown, "can_create_children": "1"}, True), ({}, True), (shown, False)):
            await self.submit("/resellers/plans/31/edit", {**form, **sent})
            self.assertIs((await self.plan_named("Gold")).can_create_children, expected, sent)

    async def test_a_pack_never_carries_it(self) -> None:
        on = {"children_right_shown": "1", "can_create_children": "1"}
        await self.submit("/resellers/plans/31/edit", {**FIXED_PLAN, "name": "Gold", **on})
        await self.submit("/resellers/plans/31/edit", {**VOLUME_PACK, "name": "Gold", **on})
        self.assertFalse((await self.plan_named("Gold")).can_create_children)

    async def test_the_forms_show_it_to_the_owner(self) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=9, telegram_id=909, referral_code="r9", role="user"))
            await session.commit()
        for path, field in (
            ("/resellers/plans/31/edit", "can_create_children"), ("/plans", "can_create_children"), ("/resellers", "children_right"),
            ("/users/9/edit?fragment=1", "children_right"),
        ):
            page = await self.call(OWNER_SESSION, "GET", path)
            self.assertEqual(page.status_code, 200)
            self.assertIn(f'name="{field}"', page.text, path)

    async def test_the_owners_choice_reaches_the_new_shop_from_each_form(self) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=9, telegram_id=909, referral_code="r9", role="user"))
            await session.commit()
        stop = AsyncMock(side_effect=ValueError("stop here"))
        with patch("app.api.reseller_pages.provision_reseller", stop), patch("app.services.resellers.provision_reseller", stop):
            for sent, expected in (("on", True), ("off", False), ("", None), ("junk", None)):
                await self.submit("/resellers", {"telegram_id": "909", "plan_id": "31", "children_right": sent})
                self.assertIs(stop.await_args.kwargs["may_create_children"], expected)
                await self.submit("/users/9/role", {"role": "reseller", "reseller_plan_id": "31", "children_right": sent})
                self.assertIs(stop.await_args.kwargs["may_create_children"], expected)
        self.assertEqual(stop.await_count, 8)

    def test_only_the_owner_may_choose(self) -> None:
        owner = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_status": "active"}
        self.assertIs(choice_from_form({"children_right": "on"}, owner), True)
        for staff in (None, {"role": "admin"}, {**owner, "org_depth": 1}, {"role": "reseller"}):
            self.assertIsNone(choice_from_form({"children_right": "on"}, staff))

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


class PanelAdminFormTests(ShopGrantCase):
    async def test_the_owners_choice_reaches_an_admin_made_a_shop(self) -> None:
        for action, call in (("web-access/reseller", self.provision), ("convert-to-reseller", self.convert)):
            for sent, expected in (("on", True), ("off", False), ("", None)):
                await self.grant({"username": PANEL_ADMIN}, {"plan_id": "1", "children_right": sent}, action=action)
                self.assertIs(call.await_args.kwargs["may_create_children"], expected, action)


class BotFlowTests(MakeResellerPlanFlowTests):
    """Runs the whole flow again with a package that has the right, plus the switch itself."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            (await session.get(ResellerPlan, 3)).can_create_children = True
            await session.commit()

    async def toggle(self, state) -> SimpleNamespace:
        callback = _callback(flow.CHILDREN_CALLBACK)
        callback.message.edit_text = AsyncMock()
        async with self.Session() as session:
            await flow.toggle_new_shop_children(
                callback, state=state, session=session, db_user=await session.get(BotUser, 1)
            )
        return callback

    async def test_the_switch_starts_as_the_package_says_and_is_one_tap(self) -> None:
        for taps, expected in ((0, True), (1, False)):
            state, _ = await self._ask()
            pg = FakePanel()
            callback = await self._choose(state, "mkres:p:3", pg)
            button = callback.message.answer.await_args.kwargs["reply_markup"].inline_keyboard[1][0]
            self.assertEqual((button.callback_data, "روشن" in button.text), (flow.CHILDREN_CALLBACK, True))
            for _tap in range(taps):
                shown = (await self.toggle(state)).message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[1][0]
                self.assertIn("خاموش", shown.text)
            made = AsyncMock(side_effect=ValueError("stop here"))
            with patch.object(flow, "provision_reseller", made):
                await self._auto_name(state, pg)
            self.assertIs(made.await_args.kwargs["may_create_children"], expected)

    async def test_it_is_hidden_where_it_has_no_effect(self) -> None:
        async with self.Session() as session:
            plan = await session.get(ResellerPlan, 3)
            plan.payg_basis, plan.payg_user_price = "user_traffic", 10
            await session.commit()
        state, _ = await self._ask()
        callback = await self._choose(state, "mkres:p:3", FakePanel())
        rows = callback.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertNotIn(flow.CHILDREN_CALLBACK, [button.callback_data for row in rows for button in row])
        self.assertTrue((await self.toggle(state)).answer.await_args.kwargs["show_alert"])


class MigrationTests(unittest.TestCase):
    def test_earlier_packages_stay_off_and_it_runs_twice(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0197_plan_children_right.py"
        spec = importlib.util.spec_from_file_location("plan_children_right_migration", path)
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
                    self.assertEqual(conn.execute(text("SELECT id, can_create_children FROM reseller_plans")).all(), [(1, False)])
                    migration.downgrade()
                    migration.downgrade()
                self.assertEqual([c["name"] for c in inspect(conn).get_columns("reseller_plans")], ["id"])
                self.assertEqual(conn.execute(text("SELECT count(*) FROM reseller_plans")).scalar_one(), 1)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
