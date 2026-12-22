"""Risky PasarGuard roles of representatives: found, explained and made safe without touching other admins."""

from __future__ import annotations

import unittest

from app.db.models import ResellerPlan, ResellerProfile
from app.services.pasarguard import PasarGuardError
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_safety import (
    RISK_ADMINS,
    RISK_ALL_USERS,
    RISK_KEEPS_CONNECTED,
    RISK_OWNER,
    RISK_PANEL,
    RISK_ROLES,
    role_risks,
    safe_role,
    safe_role_change,
)
from app.services.representative_role import add_safe_role
from app.services.representative_warnings import make_role_safe, risky_roles, uncapped_children
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import add_member

RISKY = {
    "id": 9, "name": "seller", "is_owner": False, "limits": {"max_users": 40}, "access": {"group_ids": [3]},
    "permissions": {
        "users": {"create": True, "read": True, "update": {"scope": 1}, "set_owner": True},
        "admins": {"create": True, "read": True}, "groups": {"read_simple": True, "update": True},
    },
    "disconnect_users_when_limited": False,
}


class RoleRiskTests(unittest.TestCase):
    def test_each_risk_is_named(self) -> None:
        cases = (
            ({"is_owner": True}, RISK_OWNER),
            ({"permissions": {"admins": {"read": True}}}, RISK_ADMINS),
            ({"permissions": {"admin_roles": {"update": True}}}, RISK_ROLES),
            ({"permissions": {"users": {"read": {"scope": 2}}}}, RISK_ALL_USERS),
            ({"permissions": {"users": {"delete": True}}}, RISK_ALL_USERS),
            ({"permissions": {"users": {"set_owner": True}}}, RISK_ALL_USERS),
            ({"permissions": {"settings": {"update": True}}}, RISK_PANEL),
            ({"disconnect_users_when_limited": False}, RISK_KEEPS_CONNECTED),
        )
        for role, risk in cases:
            with self.subTest(risk=risk):
                self.assertEqual(role_risks(role), [risk])

    def test_the_ready_role_is_safe_and_can_sell(self) -> None:
        role = safe_role()
        self.assertEqual(role_risks(role), [])
        self.assertTrue(role["permissions"]["users"]["create"])

    def test_making_a_role_safe_keeps_what_is_harmless(self) -> None:
        fixed = {**RISKY, **safe_role_change(RISKY)}
        self.assertEqual(role_risks(fixed), [])
        self.assertTrue(fixed["permissions"]["users"]["create"])
        self.assertEqual(fixed["permissions"]["groups"]["read_simple"], True)
        self.assertEqual(safe_role_change(fixed), {})


class RoleRepairTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        self.panel.roles[9] = dict(RISKY)
        for name in ("rep", "safe", "clerk"):
            self.panel.add(name, gb=5)
        self.give("rep", 9)
        async with self.Session() as session:
            self.rep = await add_member(session, "rep")
            await add_member(session, "safe")
            (await session.get(ResellerProfile, self.rep.profile_id)).pg_role_id = 9
            session.add(ResellerPlan(id=3, name="p", pg_role_id=9))
            await session.commit()

    def give(self, name: str, role_id: int) -> None:
        self.panel.admins[name]["role"] = dict(self.panel.roles[role_id])

    async def repair(self, role_id: int = 9) -> str:
        async with self.Session() as session:
            return await make_role_safe(session, self.panel, role_id)

    async def found(self) -> list:
        async with self.Session() as session:
            return await risky_roles(session, await self.panel.get_admins(), await self.panel.get_admin_roles())

    async def test_only_roles_of_representatives_are_reported(self) -> None:
        self.assertEqual([(r.role_id, r.usernames) for r in await self.found()], [(9, ["rep"])])
        self.give("rep", 5)
        self.give("clerk", 9)
        self.assertEqual(await self.found(), [])

    async def test_a_role_only_representatives_have_is_changed_in_place(self) -> None:
        await self.repair()
        self.assertEqual(role_risks(self.panel.roles[9]), [])
        self.assertEqual(self.panel.roles[9]["limits"], {"max_users": 40})
        self.assertEqual(await self.found(), [])
        with self.assertRaises(RoleRefused):
            await self.repair()

    async def test_a_shared_role_stays_and_its_representatives_move_to_a_safe_copy(self) -> None:
        self.give("clerk", 9)
        await self.repair()
        self.assertEqual(self.panel.roles[9], RISKY)
        self.assertEqual(self.panel.admins["clerk"]["role"]["id"], 9)
        copy = self.panel.admins["rep"]["role"]
        self.assertEqual(role_risks(copy), [])
        self.assertEqual((copy["limits"], copy["access"]), (RISKY["limits"], RISKY["access"]))
        async with self.Session() as session:
            self.assertEqual((await session.get(ResellerProfile, self.rep.profile_id)).pg_role_id, copy["id"])
            self.assertEqual((await session.get(ResellerPlan, 3)).pg_role_id, copy["id"])

    async def test_a_repeat_after_a_failure_reuses_the_copy(self) -> None:
        self.give("clerk", 9)
        self.panel.refuse["rep"] = PasarGuardError("timeout")
        with self.assertRaises(PasarGuardError):
            await self.repair()
        self.panel.refuse.clear()
        await self.repair()
        self.assertEqual(len([r for r in self.panel.roles.values() if str(r["name"]).startswith("نماینده")]), 1)
        self.assertEqual(await self.found(), [])

    async def test_a_role_no_representative_has_is_not_changed(self) -> None:
        self.give("rep", 5)
        with self.assertRaises(RoleRefused):
            await self.repair()
        self.assertEqual(self.panel.roles[9], RISKY)

    async def test_a_bot_account_that_is_not_the_panel_owner_changes_nothing(self) -> None:
        self.panel.account = {"username": "bot", "role": {"id": 5, "is_owner": False}}
        for act in (self.repair, lambda: add_safe_role(self.panel)):
            with self.assertRaises(RoleRefused):
                await act()
        self.assertEqual(self.panel.roles[9], RISKY)

    async def test_the_ready_role_is_added_once(self) -> None:
        await add_safe_role(self.panel)
        made = max(self.panel.roles)
        # The panel answers with every action listed, the ones not granted as null.
        self.panel.roles[made]["permissions"]["admins"] = {"create": None, "read": None}
        await add_safe_role(self.panel)
        self.assertEqual(max(self.panel.roles), made)


class UncappedTests(PostgresTestCase):
    async def test_only_sub_representatives_without_a_volume_are_listed(self) -> None:
        async with self.Session() as session:
            parent = await add_member(session, "rep")
            await add_member(session, "level_one", gb=None)
            await add_member(session, "with_share", parent_id=parent.principal_id, gb=5)
            await add_member(session, "none", parent_id=parent.principal_id, gb=None)
            await add_member(session, "zero", parent_id=parent.principal_id, gb=0)
            await add_member(session, "usage", parent_id=parent.principal_id, gb=None, billing_mode="payg")
            await session.commit()
            found = await uncapped_children(session)
        self.assertEqual([(c.username, c.parent_username) for c in found], [("none", "rep"), ("zero", "rep")])
