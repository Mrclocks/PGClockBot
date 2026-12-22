"""Logins and management of sub-representatives: who may act, and which passwords stop working."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.db.models import OrgPrincipal, OrgPrincipalWebIdentity, ResellerProfile
from app.services import representative_desk as desk
from app.services.org_principals import attach_org_principal_fields, get_principal
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import get_subscription
from app.services.pg_panel_access import close_pg_login, pg_login_open, pg_panel_allowed, set_pg_panel_access
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_access import close_logins_below, settle_logins
from app.services.representative_rights import (
    attach_family_rights,
    set_may_create_children,
    staff_may_create_children,
    staff_may_manage_children,
)
from app.services.representative_shares import ShareError
from app.services.web_auth import verify_password_hash
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import PASSWORD, Member, add_member

TIMEOUT = PasarGuardError("timeout")


class DeskCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        for name in ("rep", "sub", "stranger"):
            self.panel.add(name, gb=50)
            self.panel.admins[name]["password"] = PASSWORD
        for target in (
            "app.services.pasarguard.get_pg", "app.services.representative_desk.get_pg", "app.services.pg_panel_access.get_pg",
        ):
            patcher = patch(target, return_value=self.panel)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200, can_create_children=True)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=50)
            self.stranger = await add_member(session, "stranger", gb=200, can_create_children=True)
            await session.commit()

    async def staff(self, member: Member) -> dict:
        async with self.Session() as session:
            principal = await get_principal(session, member.principal_id)
            return await attach_family_rights(session, attach_org_principal_fields({"role": "principal"}, principal))

    async def profile(self, member: Member) -> ResellerProfile:
        async with self.Session() as session:
            return await session.get(ResellerProfile, member.profile_id)

    async def web_password_works(self, password: str) -> bool:
        async with self.Session() as session:
            identity = await session.get(OrgPrincipalWebIdentity, self.child.identity_id)
            return verify_password_hash(password, identity.web_password_hash)

    async def switch(self, on: bool, member: Member | None = None) -> str | None:
        staff = await self.staff(member or self.parent)
        async with self.Session() as session:
            return await desk.switch_child(session, staff, self.child.principal_id, on=on)


class ScopeTests(DeskCase):
    async def test_another_representative_and_the_child_itself_can_do_nothing(self) -> None:
        pid = self.child.principal_id
        for member in (self.stranger, self.child):
            staff = await self.staff(member)
            for name, act in (
                ("share", lambda s, st: desk.change_share(s, st, pid, gb=1, users=0)),
                ("back", lambda s, st: desk.take_back(s, st, pid)),
                ("login", lambda s, st: desk.new_login(s, st, pid)),
                ("link", lambda s, st: desk.telegram_link(s, st, pid)),
                ("off", lambda s, st: desk.switch_child(s, st, pid, on=False)),
                ("on", lambda s, st: desk.switch_child(s, st, pid, on=True)),
                ("card", lambda s, st: desk.managed_family(s, st, pid)),
            ):
                with self.subTest(member=member.pg_username, action=name):
                    async with self.Session() as session:
                        with self.assertRaises((PrincipalLifecycleError, ShareError)):
                            await act(session, staff)
        self.assertEqual(self.panel.admins["sub"]["password"], PASSWORD)
        self.assertEqual(self.panel.gb("sub"), 50)

    async def test_a_representative_lists_only_its_own(self) -> None:
        for member, expected in ((self.parent, ["sub"]), (self.stranger, [])):
            staff = await self.staff(member)
            async with self.Session() as session:
                self.assertEqual([c.username for c in await desk.list_children(session, staff)], expected)

    async def test_a_parent_cannot_be_managed_as_a_child(self) -> None:
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            with self.assertRaises((PrincipalLifecycleError, ShareError)):
                await desk.new_login(session, staff, self.stranger.principal_id)

    async def test_own_share_is_only_for_a_sub_representative(self) -> None:
        end = datetime.now(timezone.utc) + timedelta(days=9)
        async with self.Session() as session:
            (await get_subscription(session, "rep")).expires_at = end
            await session.commit()
            mine = await desk.own_share(session, await self.staff(self.child))
            self.assertEqual((mine.card.share.gb, mine.expires_at), (50, end))
            self.assertIsNone(await desk.own_share(session, await self.staff(self.parent)))


class RightsTests(DeskCase):
    async def test_rights_come_from_the_database_not_the_session(self) -> None:
        async with self.Session() as session:
            forged = {"role": "principal", "org_depth": 2, "org_status": "active", "org_principal_id": self.child.principal_id,
                      "can_create_children": True, "has_children": True}
            staff = await attach_family_rights(session, forged)
        self.assertFalse(staff_may_create_children(staff))
        self.assertFalse(staff_may_manage_children(staff))

    async def test_without_the_switch_existing_children_stay_manageable(self) -> None:
        async with self.Session() as session:
            await set_may_create_children(session, self.parent.profile_id, allow=False, actor_is_owner=True)
        staff = await self.staff(self.parent)
        self.assertFalse(staff_may_create_children(staff))
        self.assertTrue(staff_may_manage_children(staff))

    async def test_only_the_owner_sets_the_switch_and_only_on_level_one(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await set_may_create_children(session, self.parent.profile_id, allow=False, actor_is_owner=False)
            with self.assertRaises(ValueError):
                await set_may_create_children(session, self.child.profile_id, allow=True, actor_is_owner=True)
            (await session.get(ResellerProfile, self.stranger.profile_id)).billing_mode = "payg"
            await session.commit()
            with self.assertRaises(ValueError):
                await set_may_create_children(session, self.stranger.profile_id, allow=True, actor_is_owner=True)


class LoginTests(DeskCase):
    async def test_a_new_password_replaces_both_logins(self) -> None:
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            username, password = await desk.new_login(session, staff, self.child.principal_id)
        self.assertEqual(username, "sub")
        self.assertEqual(self.panel.admins["sub"]["password"], password)
        self.assertTrue(await self.web_password_works(password))
        self.assertFalse(await self.web_password_works(PASSWORD))

    async def test_an_unconfirmed_password_is_not_handed_out(self) -> None:
        self.panel.refuse["sub"] = TIMEOUT
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await desk.new_login(session, staff, self.child.principal_id)
        self.assertTrue(await self.web_password_works(PASSWORD))

    async def test_turning_off_closes_the_panel_login_and_on_needs_a_new_password(self) -> None:
        self.assertIsNone(await self.switch(False))
        closed = self.panel.admins["sub"]["password"]
        self.assertNotEqual(closed, PASSWORD)
        self.assertFalse(pg_login_open(await self.profile(self.child)))
        self.assertTrue(pg_panel_allowed(await self.profile(self.child)), "its pages come back with the account")
        async with self.Session() as session:
            self.assertEqual((await session.get(OrgPrincipal, self.child.principal_id)).status, "disabled")
        self.assertIsNone(await self.switch(True))
        self.assertEqual(self.panel.admins["sub"]["password"], closed)
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            _name, password = await desk.new_login(session, staff, self.child.principal_id)
        self.assertEqual(self.panel.admins["sub"]["password"], password)
        self.assertTrue(pg_login_open(await self.profile(self.child)))

    async def test_turning_off_leaves_customers_and_the_share_alone(self) -> None:
        await self.switch(False)
        self.assertEqual((self.panel.gb("sub"), self.panel.admins["sub"]["status"]), (50, "active"))

    async def test_a_silent_panel_is_repeated_by_the_scheduler(self) -> None:
        self.panel.refuse["sub"] = TIMEOUT
        self.assertEqual(await self.switch(False), desk.LOGIN_CLOSED_LATER)
        self.assertEqual(self.panel.admins["sub"]["password"], PASSWORD)
        self.panel.refuse.clear()
        await settle_logins(self.Session)
        self.assertNotEqual(self.panel.admins["sub"]["password"], PASSWORD)
        self.assertIsNone((await self.profile(self.child)).pg_password_rotation_enc)

    async def test_a_crash_right_after_closing_is_finished_by_the_scheduler(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            with patch.object(session, "refresh", side_effect=ConnectionError("process gone")):
                with self.assertRaises(ConnectionError):
                    await close_pg_login(session, profile)
        self.assertFalse(pg_login_open(await self.profile(self.child)))
        self.assertEqual(self.panel.admins["sub"]["password"], PASSWORD)
        await settle_logins(self.Session)
        self.assertNotEqual(self.panel.admins["sub"]["password"], PASSWORD)

    async def test_every_login_below_a_closed_parent_closes_whatever_their_number(self) -> None:
        self.panel.add("sub2", gb=10)
        self.panel.admins["sub2"]["password"] = PASSWORD
        async with self.Session() as session:
            await add_member(session, "sub2", parent_id=self.parent.principal_id, gb=10)
            await session.commit()
            with patch("app.services.representative_access.BATCH", 1):
                await close_logins_below(session, self.parent.shop_id)
        self.assertNotIn(PASSWORD, [self.panel.admins[name]["password"] for name in ("sub", "sub2")])

    async def test_closing_the_parents_panel_access_closes_its_children_too(self) -> None:
        async with self.Session() as session:
            await set_pg_panel_access(session, await session.get(ResellerProfile, self.parent.profile_id), False)
            self.assertTrue(await close_logins_below(session, self.parent.shop_id))
        self.assertNotEqual(self.panel.admins["sub"]["password"], PASSWORD)
        self.assertEqual(self.panel.admins["stranger"]["password"], PASSWORD)

    async def test_a_child_below_a_closed_parent_gets_only_a_web_password(self) -> None:
        async with self.Session() as session:
            await set_pg_panel_access(session, await session.get(ResellerProfile, self.parent.profile_id), False)
            await close_logins_below(session, self.parent.shop_id)
        closed = self.panel.admins["sub"]["password"]
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            _name, password = await desk.new_login(session, staff, self.child.principal_id)
        self.assertEqual(self.panel.admins["sub"]["password"], closed)
        self.assertTrue(await self.web_password_works(password))

    async def test_the_scheduler_closes_a_login_left_open_below_a_turned_off_account(self) -> None:
        async with self.Session() as session:
            (await session.get(OrgPrincipal, self.child.principal_id)).status = "disabled"
            await session.commit()
        await settle_logins(self.Session)
        self.assertNotEqual(self.panel.admins["sub"]["password"], PASSWORD)
        self.assertEqual(self.panel.admins["rep"]["password"], PASSWORD)
        self.assertEqual(await settle_logins(self.Session), 0)

    async def test_a_login_the_owner_closed_stays_closed_with_a_new_password(self) -> None:
        async with self.Session() as session:
            await set_pg_panel_access(session, await session.get(ResellerProfile, self.child.profile_id), False)
        closed = self.panel.admins["sub"]["password"]
        await self.switch(False)
        await self.switch(True)
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            _name, password = await desk.new_login(session, staff, self.child.principal_id)
        self.assertEqual(self.panel.admins["sub"]["password"], closed)
        self.assertFalse(pg_panel_allowed(await self.profile(self.child)))
        self.assertTrue(await self.web_password_works(password))

    async def test_a_login_closed_from_the_start_never_opens_by_a_new_password(self) -> None:
        async with self.Session() as session:
            await close_pg_login(session, await session.get(ResellerProfile, self.child.profile_id))
        closed = self.panel.admins["sub"]["password"]
        await self.switch(False)
        await self.switch(True)
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            _name, password = await desk.new_login(session, staff, self.child.principal_id)
        self.assertEqual(self.panel.admins["sub"]["password"], closed)
        profile = await self.profile(self.child)
        self.assertEqual((pg_login_open(profile), pg_panel_allowed(profile)), (False, True))
        self.assertTrue(await self.web_password_works(password))

    async def test_the_owner_may_open_one_login_below_a_closed_parent(self) -> None:
        async with self.Session() as session:
            await set_pg_panel_access(session, await session.get(ResellerProfile, self.parent.profile_id), False)
        self.assertEqual(await settle_logins(self.Session), 0)
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            _name, password = await desk.new_login(session, staff, self.child.principal_id)
        self.assertEqual(self.panel.admins["sub"]["password"], password)
