"""A sub-representative never has more permissions, or a wider PasarGuard role, than its representative."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from app.db.models import OrgPrincipal, ResellerProfile
from app.services import representative_desk as desk
from app.services.authz import shop_feature_allowed
from app.services.org_principals import attach_org_principal_fields, get_principal
from app.services.pasarguard import PasarGuardError
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_permissions import NOT_OFFERED, permission_groups_of
from app.services.representative_rights import attach_family_rights
from app.services.representative_role_follow import follow_parent_roles
from app.services.representative_shares import ShareError
from app.services.representative_unification import attach_shop_package_to_principal
from app.services.resellers import complete_reseller_setup
from tests.representative_family import Member, add_member
from tests.test_representative_shares import FamilyCase


class PermissionCase(FamilyCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.rep = await add_member(session, "boss", gb=200, can_create_children=True)
            self.kid = await add_member(session, "kid", parent_id=self.rep.principal_id, gb=20)
            self.other = await add_member(session, "other", gb=200, can_create_children=True)
            await session.commit()

    async def give(self, member: Member, permissions: str | None) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, member.profile_id)
            profile.web_permissions = profile.bot_permissions = permissions
            await session.commit()

    async def may(self, member: Member, key: str) -> bool:
        async with self.Session() as session:
            return shop_feature_allowed(key=key, profile=await session.get(ResellerProfile, member.profile_id))

    async def staff(self, member: Member) -> dict:
        async with self.Session() as session:
            principal = await get_principal(session, member.principal_id)
            base = {"role": "principal", "username": member.pg_username, "bot_user_id": member.shop_id, "permissions": []}
            return await attach_family_rights(session, attach_org_principal_fields(base, principal))


class CapTests(PermissionCase):
    async def test_narrowing_the_parent_narrows_the_child_at_once(self) -> None:
        await self.give(self.kid, "dashboard,plans,payments")
        await self.give(self.rep, "dashboard,plans,payments")
        self.assertTrue(await self.may(self.kid, "payments"))
        await self.give(self.rep, "dashboard,plans")
        self.assertFalse(await self.may(self.kid, "payments"))
        self.assertTrue(await self.may(self.kid, "plans"))
        await self.give(self.rep, "")
        self.assertFalse(await self.may(self.kid, "plans"))
        self.assertFalse(await self.may(self.kid, "dashboard"))

    async def test_a_parent_with_the_default_permissions_passes_on_only_those(self) -> None:
        await self.give(self.rep, None)
        await self.give(self.kid, "dashboard,plans,wallet_adjust")
        self.assertTrue(await self.may(self.kid, "plans"))
        self.assertFalse(await self.may(self.kid, "wallet_adjust"))

    async def test_a_level_one_shop_has_no_cap(self) -> None:
        await self.give(self.rep, "dashboard,wallet_adjust")
        self.assertTrue(await self.may(self.rep, "wallet_adjust"))

    async def test_a_new_child_starts_within_its_parents_permissions(self) -> None:
        await self.give(self.rep, "dashboard,plans")
        async with self.Session() as session:
            child = await session.get(OrgPrincipal, self.kid.principal_id)
            profile = await attach_shop_package_to_principal(session, child, pg_username="kid2")
            self.assertEqual(profile.web_permissions, "dashboard,plans")

    async def test_the_owners_edit_page_offers_a_child_only_its_parents_permissions(self) -> None:
        await self.give(self.rep, "dashboard,plans")
        async with self.Session() as session:
            groups = permission_groups_of(await session.get(ResellerProfile, self.kid.profile_id))
        self.assertEqual([perm.key for group in groups for perm in group.perms], ["plans"])


    async def test_finishing_the_setup_gives_nothing_the_owner_took_away(self) -> None:
        await self.give(self.rep, "")
        async with self.Session() as session:
            await complete_reseller_setup(session, await session.get(ResellerProfile, self.rep.profile_id), bot_only=True)
        self.assertFalse(await self.may(self.rep, "plans"))


class ChoosingTests(PermissionCase):
    async def change(self, member: Member, *keys: str) -> None:
        staff = await self.staff(member)
        async with self.Session() as session:
            await desk.change_permissions(session, staff, self.kid.principal_id, keys)

    async def test_the_parent_gives_and_takes_its_own_permissions(self) -> None:
        await self.give(self.rep, "dashboard,plans,wallet_adjust")
        await self.change(self.rep, "wallet_adjust")
        self.assertTrue(await self.may(self.kid, "wallet_adjust"))
        self.assertFalse(await self.may(self.kid, "plans"))

    async def test_what_the_parent_does_not_have_is_refused(self) -> None:
        await self.give(self.rep, "dashboard,plans")
        await self.give(self.kid, "dashboard,plans")
        for key in ("wallet_adjust", "no_such_permission"):
            with self.subTest(key=key), self.assertRaisesRegex(ShareError, NOT_OFFERED[:20]):
                await self.change(self.rep, "plans", key)
        self.assertFalse(await self.may(self.kid, "wallet_adjust"))

    async def test_nobody_else_changes_them(self) -> None:
        for member in (self.other, self.kid):
            with self.subTest(member=member.pg_username), self.assertRaises((PrincipalLifecycleError, ShareError)):
                await self.change(member, "plans")


class RoleTests(PermissionCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.told = AsyncMock()
        for name in ("notify_shop", "notify_shop_owner"):
            patcher = patch(f"app.services.billing_alerts.{name}", self.told)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("boss", "kid", "other"):
            self.panel.add(name, gb=50)

    def role(self, username: str, groups: list[int] | None, **values: object) -> None:
        role_id = max(self.panel.roles) + 1
        self.panel.roles[role_id] = {
            "id": role_id, "name": f"role {role_id}", "is_owner": False, "permissions": {}, "limits": {},
            "access": {"allowed_group_ids": groups}, "disconnect_users_when_limited": True, **values,
        }
        self.panel.admins[username]["role"] = dict(self.panel.roles[role_id])

    async def follow(self, family_of: str | None = None) -> int:
        async with self.Session() as session:
            return await follow_parent_roles(session, self.panel, family_of=family_of)

    async def test_the_child_loses_the_groups_its_parent_lost_and_a_second_pass_does_nothing(self) -> None:
        self.role("boss", [1])
        self.role("kid", [1, 2])
        self.assertEqual(await self.follow(), 1)
        self.assertEqual(self.panel.allowed("kid"), [1])
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.kid.profile_id)
            self.assertEqual(profile.pg_role_id, self.panel.admins["kid"]["role"]["id"])
        self.assertEqual(self.told.await_count, 2)
        writes = len(self.panel.writes)
        self.assertEqual(await self.follow(), 0)
        self.assertEqual(len(self.panel.writes), writes)

    async def test_a_child_with_none_of_the_groups_left_gets_its_parents(self) -> None:
        self.role("boss", [1])
        self.role("kid", [2])
        await self.follow("boss")
        self.assertEqual(self.panel.allowed("kid"), [1])

    async def test_a_child_without_a_group_limit_gets_its_parents(self) -> None:
        self.role("boss", [2])
        self.role("kid", None)
        await self.follow("kid")
        self.assertEqual(self.panel.allowed("kid"), [2])

    async def test_a_role_that_may_do_more_is_replaced_by_the_parents(self) -> None:
        self.role("boss", None, limits={"max_users": 50})
        self.role("kid", None, limits={"max_users": 500})
        await self.follow()
        role = self.panel.roles[self.panel.admins["kid"]["role"]["id"]]
        self.assertEqual(role["limits"], {"max_users": 50})

    async def test_a_narrower_child_and_another_family_are_left_alone(self) -> None:
        self.role("boss", [1, 2])
        self.role("kid", [1])
        self.assertEqual(await self.follow(), 0)
        self.role("boss", [2])
        self.assertEqual(await self.follow("other"), 0)
        self.assertEqual(self.panel.allowed("kid"), [1])

    async def test_a_lost_answer_is_finished_by_the_next_pass(self) -> None:
        self.role("boss", [1])
        self.role("kid", [1, 2])
        self.panel.refuse["kid"] = PasarGuardError("timeout")
        self.assertEqual(await self.follow(), 0)
        self.told.assert_not_awaited()
        self.panel.refuse.clear()
        self.assertEqual(await self.follow(), 1)
        self.assertEqual(self.panel.allowed("kid"), [1])
