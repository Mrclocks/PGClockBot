"""A new PasarGuard admin never gets more than the panel account that creates it.

PasarGuard itself lets any admin with ``admins.create`` hand out any non-owner role.
These tests pin PGClockBot's own ceiling: permissions by scope, limits, access lists,
features, total traffic, and the fail-closed paths when a role cannot be read.
"""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from app.services.pg_admin_create import NewAdminForm, apply_checked_admin_fields
from app.services.pg_admin_roles import AdminRoleError, resolve_new_admin_role_id
from app.services.principal_child_provisioning import level2_role_choices
from app.services.pg_role_ceiling import (
    CreatorCeiling,
    RoleCeilingError,
    assert_role_within_creator,
    capped_data_limit,
    ceiling_from_admin,
    load_creator_ceiling,
    permission_level,
    role_excess,
    roles_within_creator,
)

GB = 1024**3
OWNER_ROLE = {"id": 1, "name": "owner", "is_owner": True}
SELLER_ROLE = {
    "id": 4,
    "name": "seller",
    "is_owner": False,
    "permissions": {"users": {"create": True, "read": {"scope": 1}}, "admins": {"create": True}},
    "limits": {"max_users": 100, "data_limit_max": 50 * GB},
    "access": {"allowed_group_ids": [1, 2]},
    "features": {},
}
SMALL_ROLE = {
    "id": 5,
    "name": "small",
    "is_owner": False,
    "permissions": {"users": {"create": True, "read": {"scope": 1}}},
    "limits": {"max_users": 20, "data_limit_max": 10 * GB},
    "access": {"allowed_group_ids": [2]},
    "features": {},
}
STRONG_ROLE = {
    "id": 6,
    "name": "strong",
    "is_owner": False,
    "permissions": {"users": {"create": True, "read": True, "delete": True}, "admins": {"create": True}},
    "limits": {"max_users": None, "data_limit_max": None},
    "access": {"allowed_group_ids": None},
    "features": {},
}
ROLES = {role["id"]: role for role in (OWNER_ROLE, SELLER_ROLE, SMALL_ROLE, STRONG_ROLE)}


class FakePanel:
    """A panel account whose own role is ``own_role``; reads full roles unless told not to."""

    def __init__(
        self,
        own_role: dict[str, Any] | None,
        *,
        data_limit: int | None = None,
        overrides: dict[str, Any] | None = None,
        reads_full_roles: bool = True,
        current_admin_fails: bool = False,
    ) -> None:
        self.own_role = own_role
        self.data_limit = data_limit
        self.overrides = overrides
        self.reads_full_roles = reads_full_roles
        self.current_admin_fails = current_admin_fails

    async def get_current_admin(self) -> dict[str, Any]:
        if self.current_admin_fails:
            raise RuntimeError("panel down")
        admin: dict[str, Any] = {"username": "creator", "data_limit": self.data_limit}
        if self.own_role is not None:
            admin["role"] = dict(self.own_role)
        if self.overrides is not None:
            admin["permission_overrides"] = dict(self.overrides)
        return admin

    async def get_admin_roles(self) -> list[dict[str, Any]]:
        return [{"id": r["id"], "name": r["name"], "is_owner": r["is_owner"]} for r in ROLES.values()]

    async def get_admin_roles_with_limits(self) -> list[dict[str, Any]]:
        if not self.reads_full_roles:
            raise RuntimeError("403 admin_roles.read")
        return [dict(role) for role in ROLES.values()]

    async def get_admin_role(self, role_id: int) -> dict[str, Any]:
        if not self.reads_full_roles:
            raise RuntimeError("403 admin_roles.read")
        return dict(ROLES[int(role_id)])


def seller_ceiling(**changes: Any) -> CreatorCeiling:
    ceiling = ceiling_from_admin({"role": {**SELLER_ROLE, **changes}})
    assert ceiling is not None
    return ceiling


class PermissionLevelTests(unittest.TestCase):
    def test_levels_follow_pasarguard_scopes(self) -> None:
        self.assertEqual(permission_level(True), 2)
        self.assertEqual(permission_level({"scope": 2}), 2)
        self.assertEqual(permission_level({"scope": 1}), 1)
        for denied in (None, False, {"scope": 0}, {"scope": 9}, {"scope": "x"}, {"scope": 1, "x": 1}, "yes", 1):
            with self.subTest(value=denied):
                self.assertEqual(permission_level(denied), 0)


class RoleExcessTests(unittest.TestCase):
    def test_a_role_within_the_creator_fits(self) -> None:
        self.assertEqual(role_excess(seller_ceiling(), SMALL_ROLE), [])
        self.assertEqual(role_excess(seller_ceiling(), SELLER_ROLE), [])

    def test_an_owner_creator_has_no_ceiling(self) -> None:
        self.assertEqual(role_excess(CreatorCeiling(is_owner=True), STRONG_ROLE), [])

    def test_the_owner_role_never_fits_a_limited_creator(self) -> None:
        self.assertEqual(role_excess(seller_ceiling(), OWNER_ROLE), ["is_owner"])

    def test_a_wider_scope_or_an_extra_action_is_excess(self) -> None:
        excess = role_excess(seller_ceiling(), STRONG_ROLE)
        self.assertIn("users.read", excess)  # all users while the creator sees only its own
        self.assertIn("users.delete", excess)

    def test_unlimited_or_higher_limits_are_excess(self) -> None:
        self.assertIn("limits.max_users", role_excess(seller_ceiling(), STRONG_ROLE))
        self.assertIn("limits.data_limit_max", role_excess(seller_ceiling(), STRONG_ROLE))
        higher = {**SMALL_ROLE, "limits": {"max_users": 101, "data_limit_max": 10 * GB}}
        self.assertEqual(role_excess(seller_ceiling(), higher), ["limits.max_users"])

    def test_a_looser_lower_bound_is_excess(self) -> None:
        ceiling = seller_ceiling(limits={"data_limit_min": GB})
        self.assertEqual(role_excess(ceiling, {**SMALL_ROLE, "limits": {}}), ["limits.data_limit_min"])
        self.assertEqual(role_excess(ceiling, {**SMALL_ROLE, "limits": {"data_limit_min": 2 * GB}}), [])

    def test_overrides_count_on_both_sides(self) -> None:
        creator = ceiling_from_admin({"role": SELLER_ROLE, "permission_overrides": {"max_users": 10}})
        assert creator is not None
        self.assertEqual(role_excess(creator, SMALL_ROLE), ["limits.max_users"])
        self.assertEqual(role_excess(creator, SMALL_ROLE, overrides={"max_users": 10}), [])

    def test_group_and_template_lists_must_be_subsets(self) -> None:
        self.assertIn("access.allowed_group_ids", role_excess(seller_ceiling(), STRONG_ROLE))
        wider = {**SMALL_ROLE, "access": {"allowed_group_ids": [2, 3]}}
        self.assertEqual(role_excess(seller_ceiling(), wider), ["access.allowed_group_ids"])

    def test_an_empty_group_list_never_fits_a_limited_creator(self) -> None:
        for empty in ([], ["x"]):
            with self.subTest(empty=empty):
                role = {**SMALL_ROLE, "access": {"allowed_group_ids": empty}}
                self.assertEqual(role_excess(seller_ceiling(), role), ["access.allowed_group_ids"])

    def test_a_required_template_must_stay_required(self) -> None:
        ceiling = seller_ceiling(access={"require_template": True})
        self.assertEqual(role_excess(ceiling, {**SMALL_ROLE, "access": {}}), ["access.require_template"])

    def test_a_feature_the_creator_lacks_cannot_be_granted(self) -> None:
        ceiling = seller_ceiling(features={"can_use_next_plan": False})
        self.assertEqual(role_excess(ceiling, SMALL_ROLE), ["features.can_use_next_plan"])
        self.assertEqual(role_excess(ceiling, {**SMALL_ROLE, "features": {"can_use_next_plan": False}}), [])


class TrafficCapTests(unittest.TestCase):
    def test_a_limited_creator_caps_the_new_admin(self) -> None:
        ceiling = ceiling_from_admin({"role": SELLER_ROLE, "data_limit": 100 * GB})
        assert ceiling is not None
        self.assertEqual(capped_data_limit(ceiling, None), 100 * GB)
        self.assertEqual(capped_data_limit(ceiling, 0), 100 * GB)
        self.assertEqual(capped_data_limit(ceiling, 500 * GB), 100 * GB)
        self.assertEqual(capped_data_limit(ceiling, 20 * GB), 20 * GB)

    def test_an_unlimited_creator_keeps_the_request(self) -> None:
        self.assertIsNone(capped_data_limit(seller_ceiling(), None))
        self.assertIsNone(capped_data_limit(CreatorCeiling(is_owner=True), None))


class CreatorCeilingLoadTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unreadable_creator_is_refused(self) -> None:
        for panel in (FakePanel(None), FakePanel(SELLER_ROLE, current_admin_fails=True)):
            with self.subTest(panel=panel), self.assertRaises(RoleCeilingError):
                await load_creator_ceiling(panel)

    async def test_a_role_named_only_by_id_is_read_in_full(self) -> None:
        panel = FakePanel({"id": SELLER_ROLE["id"], "name": "seller", "is_owner": False})
        ceiling = await load_creator_ceiling(panel)
        self.assertFalse(ceiling.is_owner)
        self.assertEqual(ceiling.limits["max_users"], 100)

    async def test_a_stronger_role_is_refused_and_a_smaller_one_passes(self) -> None:
        panel = FakePanel(SELLER_ROLE)
        with self.assertRaises(RoleCeilingError):
            await assert_role_within_creator(panel, STRONG_ROLE["id"])
        await assert_role_within_creator(panel, SMALL_ROLE["id"])

    async def test_a_second_reader_reads_roles_the_creator_may_not(self) -> None:
        creator = FakePanel(SELLER_ROLE, reads_full_roles=False)
        with self.assertRaises(RoleCeilingError):
            await assert_role_within_creator(creator, SMALL_ROLE["id"])
        await assert_role_within_creator(creator, SMALL_ROLE["id"], role_reader=FakePanel(OWNER_ROLE))

    async def test_the_picker_offers_only_roles_within_the_creator(self) -> None:
        offered = await roles_within_creator(FakePanel(SELLER_ROLE), [{"id": 5}, {"id": 6}, {"id": 4}])
        self.assertEqual([role["id"] for role in offered], [5, 4])
        everything = await roles_within_creator(FakePanel(OWNER_ROLE), [{"id": 5}, {"id": 6}])
        self.assertEqual(len(everything), 2)
        self.assertEqual(await roles_within_creator(FakePanel(None), [{"id": 5}]), [])


class ResolveRoleCeilingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_limited_account_cannot_pick_a_stronger_role(self) -> None:
        with self.assertRaises(AdminRoleError):
            await resolve_new_admin_role_id(FakePanel(SELLER_ROLE), STRONG_ROLE["id"])
        self.assertEqual(await resolve_new_admin_role_id(FakePanel(SELLER_ROLE), SMALL_ROLE["id"]), 5)

    async def test_an_owner_account_picks_any_non_owner_role(self) -> None:
        self.assertEqual(await resolve_new_admin_role_id(FakePanel(OWNER_ROLE), STRONG_ROLE["id"]), 6)


class Level2RolePickerTests(unittest.IsolatedAsyncioTestCase):
    async def pick(self, parent: FakePanel) -> list[int]:
        with patch("app.services.pasarguard.get_pg_for_principal", new=AsyncMock(return_value=parent)), \
                patch("app.services.pasarguard.get_pg", return_value=FakePanel(OWNER_ROLE)):
            choices = await level2_role_choices(None, {"org_principal_id": 7})  # type: ignore[arg-type]  # session unused here
        return [choice["id"] for choice in choices]

    async def test_a_representative_is_offered_only_roles_within_its_own(self) -> None:
        self.assertEqual(await self.pick(FakePanel(SELLER_ROLE)), [4, 5])

    async def test_the_owner_client_reads_roles_the_representative_cannot(self) -> None:
        self.assertEqual(await self.pick(FakePanel(SELLER_ROLE, reads_full_roles=False)), [4, 5])

    async def test_an_unreadable_representative_is_offered_nothing(self) -> None:
        self.assertEqual(await self.pick(FakePanel(SELLER_ROLE, current_admin_fails=True)), [])

    async def test_no_principal_means_no_roles(self) -> None:
        self.assertEqual(await level2_role_choices(None, {}), [])  # type: ignore[arg-type]  # session unused here


def admin_form(**fields: str) -> NewAdminForm:
    base = {"role_raw": "", "sudo_requested": False, "data_limit_gb": "", "max_users": "", "max_hwid_per_user": ""}
    return NewAdminForm(**{**base, **fields})  # type: ignore[arg-type]  # str fields plus one bool


class AdminCreateFormTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_limited_bot_account_cannot_mint_a_stronger_admin(self) -> None:
        payload: dict[str, Any] = {}
        with self.assertRaises(ValueError):
            await apply_checked_admin_fields(FakePanel(SELLER_ROLE), payload, admin_form(role_raw="6"))
        self.assertNotIn("role_id", payload)

    async def test_overrides_above_the_creator_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            await apply_checked_admin_fields(FakePanel(SELLER_ROLE), {}, admin_form(role_raw="5", max_users="500"))

    async def test_traffic_above_a_limited_creator_is_refused_and_empty_traffic_is_capped(self) -> None:
        panel = FakePanel(SELLER_ROLE, data_limit=100 * GB)
        with self.assertRaises(ValueError):
            await apply_checked_admin_fields(panel, {}, admin_form(role_raw="5", data_limit_gb="200"))
        payload: dict[str, Any] = {}
        await apply_checked_admin_fields(panel, payload, admin_form(role_raw="5"))
        self.assertEqual(payload["data_limit"], 100 * GB)
        self.assertEqual(payload["role_id"], 5)

    async def test_hostile_numbers_are_refused(self) -> None:
        for fields in ({"data_limit_gb": "nan"}, {"data_limit_gb": "-1"}, {"max_users": "-3"}, {"max_users": "x"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                await apply_checked_admin_fields(FakePanel(OWNER_ROLE), {}, admin_form(role_raw="5", **fields))

    async def test_sudo_without_a_role_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            await apply_checked_admin_fields(FakePanel(OWNER_ROLE), {}, admin_form(sudo_requested=True))

    async def test_an_owner_account_creates_with_its_choices(self) -> None:
        payload: dict[str, Any] = {}
        await apply_checked_admin_fields(
            FakePanel(OWNER_ROLE), payload, admin_form(role_raw="6", data_limit_gb="5", max_users="7")
        )
        self.assertEqual(payload, {"role_id": 6, "data_limit": 5 * GB, "permission_overrides": {"max_users": 7}})


if __name__ == "__main__":
    unittest.main()
