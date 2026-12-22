"""Representative unification — identity, hierarchy, shop package, isolation.

Creating a sub-representative is covered in ``test_representative_creation`` and its pages in
``test_sub_representative_pages``.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.db.models import BotUser, OrgPrincipal, ResellerProfile, Role
from app.services.org_principals import (
    attach_org_principal_fields,
    create_principal,
    ensure_owner_principal,
    get_principal,
)
from app.services.principal_web_identity import ROLE_PRINCIPAL
from app.services.representative_unification import (
    descendant_shop_profile_ids,
    staff_can_manage_representatives,
    staff_is_sub_representative,
)
from app.services.secret_box import encrypt_secret
from tests.postgres_support import PostgresTestCase
from tests.representative_family import PASSWORD, Member, add_member


def _owner_staff(owner: OrgPrincipal) -> dict:
    return attach_org_principal_fields(
        {
            "role": "admin",
            "web_owner": True,
            "username": "owner",
            "pg_is_owner": True,
            "pg_permissions": ["pg_admins", "pg_users"],
            "pg_can_create_admin": True,
        },
        owner,
        visible_principal_ids=frozenset({int(owner.id)}),
    )


def _level_one(**fields: object) -> dict:
    base = {"role": "principal", "org_depth": 1, "org_principal_id": 2, "org_status": "active",
            "web_owner": False, "pg_is_owner": False}
    return {**base, **fields}


class CapabilityTests(unittest.TestCase):
    def test_the_owner_needs_the_right_to_create_admins(self) -> None:
        owner_staff = {
            "role": "admin", "web_owner": True, "pg_is_owner": True, "org_depth": 0, "org_principal_id": 1,
            "org_status": "active",
        }
        self.assertTrue(staff_can_manage_representatives(owner_staff))
        for allowed in (True, False):
            hybrid = {**owner_staff, "pg_is_owner": False, "pg_actions": {"admins": {"create": allowed}}}
            self.assertEqual(staff_can_manage_representatives(hybrid), allowed)

    def test_level_one_needs_the_owners_switch_not_a_panel_right(self) -> None:
        self.assertTrue(staff_can_manage_representatives(_level_one(can_create_children=True)))
        self.assertTrue(staff_can_manage_representatives(_level_one(has_children=True)))
        panel_right = _level_one(
            pg_can_create_admin=True, pg_actions={"admins": {"create": True}}, pg_role_name="Administrator"
        )
        self.assertFalse(staff_can_manage_representatives(panel_right))
        self.assertFalse(staff_can_manage_representatives(_level_one(can_create_children=True, org_status="disabled")))

    def test_level_two_never_manages(self) -> None:
        level_two = _level_one(org_depth=2, can_create_children=True, has_children=True, pg_can_create_admin=True)
        self.assertTrue(staff_is_sub_representative(level_two))
        self.assertFalse(staff_can_manage_representatives(level_two))


class IsolationTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.owner = await ensure_owner_principal(session)
            self.a = await add_member(session, "l1_a", can_create_children=True)
            self.b = await add_member(session, "l1_b", can_create_children=True)
            self.child_a = await add_member(session, "iso_a", parent_id=self.a.principal_id)
            self.child_b = await add_member(session, "iso_b", parent_id=self.b.principal_id)
            await session.commit()

    async def staff(self, member: Member) -> dict:
        async with self.Session() as session:
            principal = await get_principal(session, member.principal_id)
            base = {"role": ROLE_PRINCIPAL, "can_create_children": True, "has_children": True}
            return attach_org_principal_fields(base, principal)

    async def test_each_representative_reaches_only_the_shops_below_it(self) -> None:
        async with self.Session() as session:
            for staff, expected in (
                (await self.staff(self.a), {self.child_a.profile_id}),
                (await self.staff(self.b), {self.child_b.profile_id}),
                (_owner_staff(self.owner), {m.profile_id for m in (self.a, self.b, self.child_a, self.child_b)}),
                (await self.staff(self.child_a), set()),
            ):
                self.assertEqual(await descendant_shop_profile_ids(session, staff), frozenset(expected))

    async def test_a_sub_representatives_client_is_its_own_not_the_owners(self) -> None:
        from app.services.pasarguard import get_pg_for_reseller

        own = object()
        async with self.Session() as session:
            with (
                patch("app.services.pasarguard.get_pg_for_principal", new=AsyncMock(return_value=own)),
                patch("app.services.pasarguard.get_pg") as owner_client,
            ):
                self.assertIs(await get_pg_for_reseller(session, self.child_a.shop_id), own)
            self.assertFalse(owner_client.called)

    async def test_a_sub_representative_without_a_shop_is_nobody_on_the_main_bot(self) -> None:
        from app.services.bot_l2_bind import bind_l2_bot_telegram
        from app.services.bot_principal_identity import resolve_bot_org_principal

        async with self.Session() as session:
            person = BotUser(telegram_id=881001, role=Role.USER.value, referral_code="l2ownbot")
            session.add(person)
            legacy = await create_principal(
                session, parent_id=self.a.principal_id, depth=2, pg_username="legacy_l2",
                pg_password_enc=encrypt_secret(PASSWORD),
            )
            await session.flush()
            await bind_l2_bot_telegram(
                session, staff=_owner_staff(self.owner), target_principal_id=int(legacy.id),
                telegram_id=int(person.telegram_id), admin_ids={99001},
            )
            legacy.bot_user_id = int(person.id)
            await session.flush()
            self.assertIsNone(await resolve_bot_org_principal(
                session, db_user=person, is_reseller_bot=False, admin_ids=frozenset({99001})
            ))

    async def test_a_sub_representative_is_itself_only_on_its_own_bot(self) -> None:
        from app.services.bot_principal_identity import resolve_bot_org_principal

        async with self.Session() as session:
            person = await session.get(BotUser, self.child_a.shop_id)
            admins = frozenset({99001})
            self.assertIsNone(
                await resolve_bot_org_principal(session, db_user=person, is_reseller_bot=False, admin_ids=admins)
            )
            on_own_bot = await resolve_bot_org_principal(
                session, db_user=person, is_reseller_bot=True, reseller_profile_id=self.child_a.profile_id,
                reseller_owner_id=self.child_a.shop_id,
            )
            self.assertEqual(int(on_own_bot.id), self.child_a.principal_id)

    async def test_its_password_change_goes_through_its_own_client(self) -> None:
        from app.services.resellers import apply_reseller_panel_password

        own = AsyncMock()
        async with self.Session() as session:
            shop = await session.get(ResellerProfile, self.child_a.profile_id)
            with (
                patch("app.services.pasarguard.get_pg_for_principal", new=AsyncMock(return_value=own)),
                patch("app.services.pasarguard.get_pg") as owner_client,
            ):
                await apply_reseller_panel_password(session, shop, "NewPass12!@ab", sync_pg=True)
        self.assertTrue(own.modify_admin.await_count)
        self.assertFalse(owner_client.called)


class IdentityTests(unittest.TestCase):
    def test_synthetic_telegram_id_is_not_authority(self) -> None:
        from app.services.platform_identity import (
            is_bot_platform_admin,
            is_synthetic_telegram_id,
        )
        from app.services.reseller_access import is_bot_admin_id, parse_telegram_ids

        self.assertTrue(is_synthetic_telegram_id(-99))
        self.assertTrue(is_synthetic_telegram_id(0))
        self.assertFalse(is_synthetic_telegram_id(1001))
        self.assertFalse(
            is_bot_platform_admin(
                type("U", (), {"role": "user", "telegram_id": -99})(),
                admin_ids={-99},
            )
        )
        self.assertNotIn(-99, parse_telegram_ids("-99,12"))
        profile = type("P", (), {"bot_admin_ids": "-99,12"})()
        self.assertFalse(is_bot_admin_id(profile, -99))
        self.assertTrue(is_bot_admin_id(profile, 12))


class NavigationTests(unittest.TestCase):
    def test_product_ui_is_resellers_not_principals_nav(self) -> None:
        from tests.sidebar_view import owner_sidebar, sidebar

        self.assertIn(("نمایندگان من", "/resellers"), sidebar("reseller", perms=("dashboard",), add_rep=True)["shop"])
        self.assertIn(("نمایندگان", "/resellers"), owner_sidebar()["shop"])
        self.assertNotIn("نمایندگان", [label for label, _ in sidebar("admin", owner=True)["shop"]])
        self.assertNotIn("/principals", [h for nav in owner_sidebar().values() for _, h in nav])


if __name__ == "__main__":
    unittest.main()
