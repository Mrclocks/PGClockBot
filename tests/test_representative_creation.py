"""Creating a sub-representative: split first, admin second, and nothing half-made after a lost answer."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select, update

from app.db.models import OrgPrincipal, OrgPrincipalProvision, PgAdminSubscription, ResellerProfile, Setting
from app.services.org_principals import attach_org_principal_fields, ensure_owner_principal, get_principal
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import get_subscription
from app.services.pg_panel_access import pg_login_open, pg_panel_allowed
from app.services.pg_role_safety import role_risks
from app.services.principal_child_provisioning import (
    ChildProvisionError,
    Level2ProvisionRequest,
    provision_level2_child,
    scoped_idempotency_key,
)
from app.services.principal_provisioning import (
    Level1ProvisionRequest,
    PrincipalProvisionError,
    provision_level1_principal,
)
from app.services.representative_creation import finish_pending_children
from app.services.representative_rights import attach_family_rights
from app.services.representative_shares import total_of
from app.services.secret_box import decrypt_secret
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

TIMEOUT = PasarGuardError("timeout")
REFUSED = PasarGuardError("bad payload", 422)


class CreationCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        patcher = patch("app.services.pasarguard.get_pg", return_value=self.panel)
        patcher.start()
        self.addCleanup(patcher.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200, users=100, can_create_children=True)
            self.other = await add_member(session, "other", gb=200, can_create_children=False)
            await session.commit()
        self.panel.add("rep", gb=200, users=100)
        self.panel.add("other", gb=200)

    async def staff(self, member: Member) -> dict:
        async with self.Session() as session:
            principal = await get_principal(session, member.principal_id)
            return await attach_family_rights(
                session, attach_org_principal_fields({"role": "principal", "username": member.pg_username}, principal)
            )

    async def create(self, name: str = "sub_one", *, gb: int = 50, users: int = 10, key: str = "k1", member: Member | None = None):
        staff = await self.staff(member or self.parent)
        async with self.Session() as session:
            return await provision_level2_child(
                session, staff, Level2ProvisionRequest(pg_username=name, idempotency_key=key, gb=gb, users=users)
            )

    async def refused(self, code: str, **kwargs) -> None:
        with self.assertRaises(ChildProvisionError) as caught:
            await self.create(**kwargs)
        self.assertEqual(caught.exception.code, code)

    async def children(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(OrgPrincipal).where(OrgPrincipal.depth == 2)))

    async def assert_nothing_made(self) -> None:
        self.assertEqual(await self.children(), 0)
        self.assertEqual(self.panel.gb("rep"), 200)
        async with self.Session() as session:
            self.assertEqual(total_of(await get_subscription(session, "rep")).gb, 200)
            self.assertIsNone(await get_subscription(session, "sub_one"))

    async def age_pending(self) -> None:
        async with self.Session() as session:
            await session.execute(
                update(OrgPrincipalProvision).values(created_at=datetime.now(timezone.utc) - timedelta(minutes=5))
            )
            await session.commit()


class CreateTests(CreationCase):
    async def test_the_share_leaves_the_parent_and_the_child_gets_the_parents_role(self) -> None:
        result = await self.create()
        self.assertTrue(result.created)
        self.assertFalse(result.pending)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub_one")), (150, 50))
        self.assertEqual((self.panel.users("rep"), self.panel.users("sub_one")), (90, 10))
        self.assertEqual(self.panel.admins["sub_one"]["role"]["id"], 5)
        async with self.Session() as session:
            child = await session.get(OrgPrincipal, result.principal.id)
            profile = await session.get(ResellerProfile, child.reseller_profile_id)
            self.assertEqual((child.parent_id, child.depth), (self.parent.principal_id, 2))
            self.assertEqual((profile.billing_mode, profile.allow_volume_oversell), ("fixed", False))
            self.assertTrue(profile.shares_parent_package)

    async def test_the_panel_login_starts_closed_with_a_password_nobody_is_shown(self) -> None:
        result = await self.create()
        on_panel = self.panel.admins["sub_one"]["password"]
        self.assertNotEqual(on_panel, result.password)
        async with self.Session() as session:
            child = await session.get(OrgPrincipal, result.principal.id)
            profile = await session.get(ResellerProfile, child.reseller_profile_id)
            self.assertFalse(pg_login_open(profile))
            self.assertTrue(pg_panel_allowed(profile), "its users are still managed on the pages of this panel")
            self.assertEqual(decrypt_secret(child.pg_password_enc), on_panel, "the bot itself still logs in")

    async def test_the_family_never_holds_more_than_was_bought_while_creating(self) -> None:
        self.panel.admins.pop("other")
        await self.create()
        self.assertLessEqual(self.panel.highest_family_gb, 200)

    async def test_a_repeated_form_makes_one_child_and_does_not_show_the_password_again(self) -> None:
        first = await self.create()
        again = await self.create()
        self.assertEqual((again.created, again.password, again.principal.id), (False, "", first.principal.id))
        self.assertEqual(await self.children(), 1)

    async def test_the_same_key_of_another_representative_reads_nothing(self) -> None:
        await self.create()
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.id == self.other.profile_id).values(can_create_children=True)
            )
            await session.commit()
        await self.refused("pg_username_taken", member=self.other)

    async def test_the_same_key_makes_each_representative_its_own_child(self) -> None:
        first = await self.create()
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.id == self.other.profile_id).values(can_create_children=True)
            )
            await session.commit()
        second = await self.create("sub_two", member=self.other)
        self.assertTrue(second.created)
        self.assertEqual((first.parent_id, second.parent_id), (self.parent.principal_id, self.other.principal_id))

    async def test_the_owners_form_cannot_replay_a_childs_key(self) -> None:
        await self.create()
        async with self.Session() as session:
            owner = attach_org_principal_fields(
                {"role": "admin", "web_owner": True, "pg_is_owner": True, "pg_permissions": ["pg_admins"]},
                await ensure_owner_principal(session),
            )
            with self.assertRaises(PrincipalProvisionError):
                await provision_level1_principal(session, owner, Level1ProvisionRequest(
                    pg_username="level_one", pg_password="AaBb12!@CdEf", pg_role_id=5,
                    idempotency_key=scoped_idempotency_key(self.parent.principal_id, "k1"),
                ))

    async def test_the_shop_name_prefix_and_suffix_apply(self) -> None:
        async with self.Session() as session:
            session.add_all([Setting(key="shop_username_prefix", value="xcel"), Setting(key="shop_username_suffix", value="vip")])
            await session.commit()
        self.assertEqual((await self.create()).pg_username, "xcel_sub_one_vip")
        self.assertIn("xcel_sub_one_vip", self.panel.admins)

    async def test_two_forms_at_once_cannot_take_the_same_volume(self) -> None:
        results = await asyncio.gather(
            self.create("sub_one", gb=150, key="a"), self.create("sub_two", gb=150, key="b"), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(r, ChildProvisionError) for r in results), 1)
        self.assertEqual(await self.children(), 1)
        self.assertEqual(self.panel.gb("rep"), 50)

    async def test_a_double_tap_makes_one_and_both_answers_name_it(self) -> None:
        results = await asyncio.gather(*(self.create() for _ in range(3)))
        self.assertEqual(sum(result.created for result in results), 1)
        self.assertEqual(len({int(result.principal.id) for result in results}), 1)
        self.assertEqual((await self.children(), self.panel.gb("rep")), (1, 150))

    async def test_more_than_the_free_volume_is_refused(self) -> None:
        await self.refused("no_room", gb=201)
        await self.refused("no_room", users=101)
        await self.assert_nothing_made()

    async def test_bad_numbers_are_refused(self) -> None:
        for gb, users in ((0, 5), (-1, 5), (True, 5), (10**9, 5), (10, -1)):
            with self.subTest(gb=gb, users=users):
                await self.refused("share_invalid", gb=gb, users=users)
        await self.assert_nothing_made()


class PermissionTests(CreationCase):
    async def test_without_the_owners_switch_nothing_is_created(self) -> None:
        await self.refused("not_allowed", member=self.other)
        self.assertEqual(await self.children(), 0)

    async def test_the_switch_is_read_again_from_the_database(self) -> None:
        staff = await self.staff(self.other) | {"can_create_children": True}
        async with self.Session() as session:
            with self.assertRaises(ChildProvisionError):
                await provision_level2_child(
                    session, staff, Level2ProvisionRequest(pg_username="sub_one", idempotency_key="k", gb=5)
                )

    async def test_a_sub_representative_cannot_create_one(self) -> None:
        made = await self.create()
        async with self.Session() as session:
            profile_id = (await session.get(OrgPrincipal, made.principal.id)).reseller_profile_id
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == profile_id).values(can_create_children=True))
            await session.commit()
        member = Member(made.principal.id, 0, 0, "sub_one", 0)
        await self.refused("not_level1", name="sub_two", key="k2", member=member)

    async def test_the_owner_and_nobody_cannot_create_one(self) -> None:
        async with self.Session() as session:
            owner = attach_org_principal_fields({"role": "admin", "web_owner": True}, await ensure_owner_principal(session))
            for staff, code in ((owner, "owner_creates_l1_only"), (None, "unauthenticated")):
                with self.assertRaises(ChildProvisionError) as caught:
                    await provision_level2_child(
                        session, staff, Level2ProvisionRequest(pg_username="sub_one", idempotency_key="k", gb=5)
                    )
                self.assertEqual(caught.exception.code, code)

    async def test_a_representative_turned_off_meanwhile_cannot_create(self) -> None:
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            (await session.get(OrgPrincipal, self.parent.principal_id)).status = "disabled"
            await session.commit()
            with self.assertRaises(ChildProvisionError) as caught:
                await provision_level2_child(
                    session, staff, Level2ProvisionRequest(pg_username="sub_one", idempotency_key="k", gb=5)
                )
        self.assertEqual(caught.exception.code, "parent_disabled")

    async def test_a_pay_per_use_or_ended_representative_cannot_create(self) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            sub.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
            await session.commit()
        await self.refused("parent_stopped")
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).billing_mode = "payg"
            await session.commit()
        await self.refused("not_allowed")
        await self.assert_nothing_made()

    async def test_below_an_unsafe_role_the_child_gets_its_safe_copy(self) -> None:
        for number, change in enumerate((
            {"permissions": {"admins": {"create": True}}},
            {"permissions": {"users": {"read": True}}},
            {"disconnect_users_when_limited": False},
        )):
            with self.subTest(change=change):
                self.panel.roles[5].update({
                    "permissions": {}, "limits": {"max_users": 9}, "disconnect_users_when_limited": True, **change,
                })
                await self.create(name=f"sub_{number}", key=f"key-{number}", gb=5)
                role = self.panel.admins[f"sub_{number}"]["role"]
                self.assertNotEqual(role["id"], 5)
                self.assertEqual((role_risks(role), role["limits"]), ([], {"max_users": 9}))
        self.assertEqual(self.panel.admins["rep"]["role"]["id"], 5, "the representative itself keeps its role")

    async def test_nothing_is_made_when_the_safe_copy_cannot_be(self) -> None:
        self.panel.roles[5]["permissions"] = {"admins": {"create": True}}
        with patch.object(self.panel, "create_admin_role", AsyncMock(side_effect=PasarGuardError("down"))):
            await self.refused("role_not_safe")
        await self.assert_nothing_made()

    async def test_an_existing_admin_is_never_taken_over(self) -> None:
        self.panel.add("sub_one", gb=5)
        await self.refused("pg_username_taken")
        await self.refused("pg_username_taken", name="other", key="k2")
        self.assertEqual(self.panel.gb("sub_one"), 5)
        self.assertEqual(await self.children(), 0)


class PanelFailureTests(CreationCase):
    async def test_a_database_failure_never_reaches_the_panel(self) -> None:
        with patch("app.services.representative_creation.write_share", side_effect=RuntimeError("db")):
            with self.assertRaises(RuntimeError):
                await self.create()
        await self.assert_nothing_made()
        self.assertNotIn("sub_one", self.panel.admins)

    async def test_a_refusal_gives_the_share_back(self) -> None:
        self.panel.refuse["sub_one"] = REFUSED
        await self.refused("panel_refused")
        await self.assert_nothing_made()
        del self.panel.refuse["sub_one"]
        self.assertTrue((await self.create(key="k2")).created)

    async def test_an_unreadable_panel_makes_nothing(self) -> None:
        self.panel.unreadable.add("rep")
        await self.refused("panel_unavailable")
        self.panel.unreadable.clear()
        await self.assert_nothing_made()

    async def test_a_parent_that_cannot_be_lowered_stops_the_creation(self) -> None:
        self.panel.refuse["rep"] = TIMEOUT
        await self.refused("panel_unavailable")
        self.panel.refuse.clear()
        self.assertNotIn("sub_one", self.panel.admins)
        self.assertEqual(await self.children(), 0)

    async def test_a_lost_answer_after_the_admin_was_made_is_a_success(self) -> None:
        self.panel.lose_answer["sub_one"] = TIMEOUT
        self.assertFalse((await self.create()).pending)

    async def test_a_silent_panel_leaves_it_pending_and_the_scheduler_finishes_it(self) -> None:
        self.panel.refuse["sub_one"] = TIMEOUT
        result = await self.create()
        self.assertTrue(result.pending)
        self.assertEqual(self.panel.gb("rep"), 150)
        self.panel.refuse.clear()
        self.assertEqual(await finish_pending_children(self.Session, self.panel), 0)  # still the request's own
        await self.age_pending()
        self.assertEqual(await finish_pending_children(self.Session, self.panel), 1)
        async with self.Session() as session:
            stored = (await session.get(OrgPrincipal, result.principal.id)).pg_password_enc
        self.assertEqual(self.panel.admins["sub_one"]["password"], decrypt_secret(stored))
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub_one")), (150, 50))
        self.assertEqual(await finish_pending_children(self.Session, self.panel), 0)

    async def test_the_scheduler_does_not_adopt_somebody_elses_admin(self) -> None:
        self.panel.refuse["sub_one"] = TIMEOUT
        await self.create()
        self.panel.refuse.clear()
        self.panel.add("sub_one", gb=7)
        await self.age_pending()
        await finish_pending_children(self.Session, self.panel)
        self.assertEqual(self.panel.gb("sub_one"), 7)
        self.assertEqual(await self.children(), 0)
        async with self.Session() as session:
            self.assertIsNone(await session.scalar(
                select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "sub_one")
            ))
        self.assertEqual(self.panel.gb("rep"), 200)
