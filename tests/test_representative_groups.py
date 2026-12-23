"""Groups of representatives: a package or a parent limits them on the panel, and nobody else changes."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from app.bot import form_wizard
from app.bot.handlers import reseller_reps
from app.db.models import BotUser, Plan, ResellerPlan
from app.services import representative_desk as desk
from app.services.pasarguard import PasarGuardError
from app.services.plans_catalog import load_pg_plan_options
from app.services.principal_child_provisioning import ChildProvisionError, Level2ProvisionRequest, provision_level2_child
from app.services.principal_l2_lifecycle import PrincipalLifecycleError
from app.services.representative_creation import finish_pending_children
from app.services.representative_group_roles import GroupError, plan_role_id
from app.services.representative_role import default_role_id, ready_role_id
from app.services.reseller_package import switch_blocker
from app.services.reseller_plan_payg import PlanFlag, toggle_plan_flag
from app.services.resellers import provision_reseller
from tests.postgres_support import scoped_sync_engine
from tests.test_representative_creation import CreationCase

TUNNEL, DIRECT = 1, 2
TIMEOUT = PasarGuardError("timeout")


class GroupCase(CreationCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch("app.services.representative_desk.get_pg", return_value=self.panel)
        patcher.start()
        self.addCleanup(patcher.stop)

    def limit_role(self, *groups: int) -> None:
        """Limit the role every seeded admin has."""
        self.panel.roles[5]["access"] = {"require_template": False, "allowed_group_ids": list(groups)}

    async def make(self, *groups: int, name: str = "sub_one"):
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            return await provision_level2_child(session, staff, Level2ProvisionRequest(
                pg_username=name, idempotency_key=name, gb=10, users=5, group_ids=groups,
            ))

    async def change(self, principal_id: int, *groups: int, member=None):
        staff = await self.staff(member or self.parent)
        async with self.Session() as session:
            return await desk.change_groups(session, staff, principal_id, groups)


class ChildGroupTests(GroupCase):
    async def test_a_parent_with_two_groups_passes_on_only_the_tunnel(self) -> None:
        self.limit_role(TUNNEL, DIRECT)
        await self.make(TUNNEL)
        self.assertEqual(self.panel.allowed("sub_one"), [TUNNEL])
        self.assertEqual(self.panel.allowed("rep"), [TUNNEL, DIRECT], "the parent keeps its own")
        self.assertEqual(self.panel.admins["rep"]["role"]["id"], 5)

    async def test_every_group_of_the_parent_is_the_parents_own_role(self) -> None:
        await self.make(TUNNEL, DIRECT)
        self.assertEqual(self.panel.admins["sub_one"]["role"]["id"], 5)
        self.assertEqual(len(self.panel.roles), 1)

    async def test_a_group_the_parent_does_not_have_is_refused_before_anything_is_made(self) -> None:
        self.limit_role(TUNNEL)
        for groups in ((DIRECT,), (TUNNEL, DIRECT), (99,)):
            with self.subTest(groups=groups), self.assertRaises(ChildProvisionError) as caught:
                await self.make(*groups)
            self.assertEqual(caught.exception.code, "groups_refused")
        await self.assert_nothing_made()

    async def test_the_same_choice_uses_one_role(self) -> None:
        for name in ("sub_one", "sub_two"):
            await self.make(TUNNEL, name=name)
        self.assertEqual(len(self.panel.roles), 2)

    async def test_a_lost_creation_is_finished_with_the_chosen_groups(self) -> None:
        with patch.object(self.panel, "create_admin", AsyncMock(side_effect=TIMEOUT)):
            self.assertTrue((await self.make(TUNNEL)).pending)
        await self.age_pending()
        self.assertEqual(await finish_pending_children(self.Session, self.panel), 1)
        self.assertEqual(self.panel.allowed("sub_one"), [TUNNEL])

    async def test_groups_change_later_and_come_back(self) -> None:
        pid = (await self.make()).principal.id
        self.assertEqual((await self.change(pid, DIRECT)).names, "مستقیم")
        self.assertEqual(self.panel.allowed("sub_one"), [DIRECT])
        await self.change(pid, TUNNEL, DIRECT)
        self.assertIsNone(self.panel.allowed("sub_one"))
        self.assertEqual(self.panel.gb("sub_one"), 10)
        for groups in ((), (99,)):
            with self.subTest(groups=groups), self.assertRaises(GroupError):
                await self.change(pid, *groups)

    async def test_another_representative_changes_nothing(self) -> None:
        pid = (await self.make()).principal.id
        with self.assertRaises(PrincipalLifecycleError):
            await self.change(pid, TUNNEL, member=self.other)
        self.assertIsNone(self.panel.allowed("sub_one"))

    async def test_a_lost_answer_is_reported_and_saving_again_finishes(self) -> None:
        pid = (await self.make()).principal.id
        self.panel.lose_answer["sub_one"] = TIMEOUT
        with self.assertRaises(GroupError):
            await self.change(pid, TUNNEL)
        await self.change(pid, TUNNEL)
        self.assertEqual(self.panel.allowed("sub_one"), [TUNNEL])

    async def test_a_child_that_reaches_more_than_its_parent_is_shown_and_narrowed(self) -> None:
        pid = (await self.make()).principal.id
        self.panel.roles[8] = {**self.panel.roles[5], "id": 8, "access": {"allowed_group_ids": [TUNNEL]}}
        self.panel.admins["rep"]["role"] = dict(self.panel.roles[8])
        async with self.Session() as session:
            access = await desk.groups_of(session, await desk.managed_family(session, await self.staff(self.parent), pid))
        self.assertTrue(access.reaches_more and access.is_choosable)
        await self.change(pid, TUNNEL)
        self.assertEqual(self.panel.allowed("sub_one"), [TUNNEL])

    async def test_sale_plans_of_a_removed_group_are_counted(self) -> None:
        child = (await self.make()).principal
        async with self.Session() as session:
            shop_id = (await desk.managed_family(session, await self.staff(self.parent), child.id)).child_shop_id
            for groups, active in (("1", True), ("1,2", True), ("2", False)):
                session.add(Plan(name=groups, price=1, duration_days=30, owner_reseller_id=shop_id, pg_group_ids=groups, is_active=active))
            await session.commit()
        self.assertEqual((await self.change(child.id, TUNNEL)).broken_plans, 1)


class PackageGroupTests(GroupCase):
    async def give(self, *, limited: bool, groups: str = "1", role_id: int | None = None, telegram_id: int = 77) -> str:
        async with self.Session() as session:
            user = BotUser(telegram_id=telegram_id, referral_code=f"r{telegram_id}", role="user")
            plan = ResellerPlan(
                name="p", price=1, plan_kind="subscription", billing_mode="fixed", duration_days=30, included_gb=5,
                included_users=5, pg_group_ids=groups, pg_role_id=role_id, limit_to_groups=limited,
            )
            session.add_all([user, plan])
            await session.commit()
            made = await provision_reseller(session, user=user, plan=plan, panel_base_url="https://panel")
        return made["pg_username"]

    async def test_a_limited_package_gives_only_its_groups(self) -> None:
        self.assertEqual(self.panel.allowed(await self.give(limited=True)), [TUNNEL])

    async def test_an_earlier_package_gives_the_role_it_gave_before(self) -> None:
        name = await self.give(limited=False, role_id=5)
        self.assertEqual(self.panel.admins[name]["role"]["id"], 5)
        self.assertEqual(len(self.panel.roles), 1)

    async def test_the_limited_role_is_never_taken_for_the_ready_made_one(self) -> None:
        self.panel.roles[6] = {**self.panel.roles[5], "id": 6, "name": "second"}
        limited = await self.give(limited=True)
        free = await self.give(limited=False, telegram_id=78)
        self.assertEqual((self.panel.allowed(limited), self.panel.allowed(free)), ([TUNNEL], None))
        only_limited = MagicMock(get_admin_roles_with_limits=AsyncMock(
            return_value=[{**role, "is_owner": False} for role in self.panel.roles.values() if role.get("access")]
        ), create_admin_role=AsyncMock(return_value={"id": 40}))
        self.assertEqual((await default_role_id(only_limited), await ready_role_id(only_limited)), (40, 40))

    async def test_the_chosen_role_is_narrowed_never_widened(self) -> None:
        self.limit_role(DIRECT)
        self.assertEqual(self.panel.allowed(await self.give(limited=True, groups="1,2", role_id=5)), [DIRECT])

    async def test_nothing_is_made_when_the_limit_cannot_be(self) -> None:
        silent = AsyncMock(side_effect=TIMEOUT)
        cases = (("99", "get_admins"), ("1", "get_groups_simple"), ("1", "create_admin_role"))
        for number, (groups, method) in enumerate(cases):
            before = set(self.panel.admins)
            with self.subTest(method=method), patch.object(self.panel, method, silent), self.assertRaises(GroupError):
                await self.give(limited=True, groups=groups, role_id=5, telegram_id=100 + number)
            self.assertEqual(set(self.panel.admins), before)

    async def test_a_panel_without_roles_refuses_a_limited_package(self) -> None:
        with self.assertRaises(GroupError):
            await plan_role_id(self.panel, ResellerPlan(pg_group_ids="1", limit_to_groups=True), None)

    async def test_a_representative_may_not_leave_the_limit_by_itself(self) -> None:
        def package(plan_id: int, *, limited: bool) -> ResellerPlan:
            return ResellerPlan(id=plan_id, price=1, plan_kind="subscription", billing_mode="fixed", is_active=True,
                                pg_group_ids="1", web_permissions="plans", limit_to_groups=limited)

        self.assertIsNone(switch_blocker(package(1, limited=True), package(2, limited=True)))
        self.assertIsNotNone(switch_blocker(package(1, limited=True), package(2, limited=False)))

    async def test_the_bot_switch_works_on_every_package(self) -> None:
        async with self.Session() as session:
            plan = ResellerPlan(name="p", price=1, plan_kind="subscription", billing_mode="fixed", pg_group_ids="1")
            session.add(plan)
            await session.commit()
            self.assertFalse(plan.limit_to_groups)
            self.assertTrue((await toggle_plan_flag(session, plan.id, PlanFlag.GROUPS)).limit_to_groups)
            self.assertFalse((await toggle_plan_flag(session, plan.id, PlanFlag.GROUPS)).limit_to_groups)


class TemplateTests(unittest.IsolatedAsyncioTestCase):
    async def test_templates_of_other_groups_are_not_offered_for_a_sale_plan(self) -> None:
        panel = MagicMock(
            ensure_token=AsyncMock(), get_groups_simple=AsyncMock(return_value=[{"id": 1, "name": "تانل"}]),
            get_user_templates=AsyncMock(return_value=[{"id": 4, "group_ids": [1]}, {"id": 5, "group_ids": [1, 2]}, {"id": 6}]),
        )
        for allowed, expected in (([1], [4, 6]), (None, [4, 5, 6])):
            staff = {"role": "reseller", "pg_access": {"allowed_group_ids": allowed}}
            with (
                patch("app.services.plans_catalog.staff_pg_read_client", AsyncMock(return_value=panel)),
                patch("app.services.plans_catalog.trust_pg_list_scope", return_value=True),
            ):
                templates, _groups, error = await load_pg_plan_options(staff)
            self.assertEqual(([t["id"] for t in templates], error), (expected, None))


class ShopBotTests(GroupCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        data: dict = {}
        self.state = MagicMock(
            get_data=AsyncMock(side_effect=lambda: dict(data)), set_state=AsyncMock(),
            update_data=AsyncMock(side_effect=lambda values=None, **kw: data.update(values or {}, **kw)),
        )
        self.data = data
        for patcher in (patch.object(form_wizard, "ask_text", AsyncMock()), patch.object(form_wizard, "safe_edit_text", AsyncMock())):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def tap(self, *taps: str) -> MagicMock:
        staff, callback = await self.staff(self.parent), MagicMock()
        with patch.object(reseller_reps, "shop_owner_staff", AsyncMock(return_value=staff)):
            async with self.Session() as session:
                for data in taps:
                    callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
                    await form_wizard.wizard_callback(
                        callback, session, SimpleNamespace(id=1), self.state, is_reseller_bot=True, reseller_owner_id=1
                    )
        return callback

    async def start(self, principal_id: int) -> None:
        async with self.Session() as session:
            await form_wizard.start_wizard(
                MagicMock(answer=AsyncMock()), self.state, session, wizard=reseller_reps.GROUPS_WIZARD,
                actor=await self.staff(self.parent), initial={"principal_id": principal_id},
            )

    async def test_switches_choose_the_groups_and_an_empty_choice_does_not_go_on(self) -> None:
        pid = (await self.make()).principal.id
        await self.start(pid)
        empty = await self.tap("wz:kidgrp:t:0", "wz:kidgrp:t:1", "wz:kidgrp:d")
        self.assertTrue(empty.answer.await_args.kwargs["show_alert"])
        self.assertTrue((await self.tap("wz:kidgrp:t:9")).answer.await_args.kwargs["show_alert"])
        await self.tap("wz:kidgrp:t:0", "wz:kidgrp:d", "wz:kidgrp:ok")
        self.assertEqual(self.panel.allowed("sub_one"), [TUNNEL])

    async def test_a_parent_with_one_group_is_not_asked(self) -> None:
        self.limit_role(TUNNEL)
        async with self.Session() as session:
            await form_wizard.start_wizard(
                MagicMock(answer=AsyncMock()), self.state, session, wizard=reseller_reps.GROUPS_WIZARD,
                actor=await self.staff(self.parent), initial={},
            )
        self.assertNotIn("options", self.data[form_wizard.STATE_KEY])


class MigrationTests(unittest.TestCase):
    def test_earlier_packages_stay_unlimited_and_it_runs_twice(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0193_plan_group_limit.py"
        spec = importlib.util.spec_from_file_location("plan_group_limit_migration", path)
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
                    self.assertEqual(conn.execute(text("SELECT id, limit_to_groups FROM reseller_plans")).all(), [(1, False)])
                    migration.downgrade()
                    migration.downgrade()
                self.assertEqual([c["name"] for c in inspect(conn).get_columns("reseller_plans")], ["id"])
                self.assertEqual(conn.execute(text("SELECT count(*) FROM reseller_plans")).scalar_one(), 1)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
