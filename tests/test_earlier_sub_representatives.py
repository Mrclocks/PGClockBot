"""Representatives from before shares existed keep working exactly as they did, until somebody gives a share."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services import representative_desk as desk
from app.services.org_principals import attach_org_principal_fields, get_principal
from app.services.pg_admin_subscription import get_subscription, sync_pg_capacity_from_sub
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.provision_gate import hold_create_volume
from app.services.representative_access import settle_logins
from app.services.representative_cascade import settle_children
from app.services.representative_creation_rights import settle_creation_rights
from app.services.representative_limits import push_pending_limits
from app.services.representative_rights import attach_family_rights
from app.services.representative_shares import NOTHING, shares_passed_on
from app.services.reseller_shop_gates import assert_buys_from_the_platform
from app.services.volume_allocation import committed_bytes
from app.services.volume_count import recount_now
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import PASSWORD, Member, add_member

GB = 1024**3


class EarlierCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        self.panel.add("rep", gb=200, used_gb=120)
        self.panel.add("capped", gb=50)
        self.panel.add("free")
        for admin in self.panel.admins.values():
            admin["password"] = PASSWORD
        for target in (
            "app.services.pasarguard.get_pg", "app.services.representative_desk.get_pg", "app.services.pg_panel_access.get_pg",
        ):
            patcher = patch(target, return_value=self.panel)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200, can_create_children=True)
            below = {"parent_id": self.parent.principal_id, "in_family": False}
            self.capped = await add_member(session, "capped", gb=50, **below)
            self.free = await add_member(session, "free", gb=None, **below)
            await session.commit()

    async def set(self, model: type, where: object, **values: object) -> None:
        async with self.Session() as session:
            await session.execute(update(model).where(where).values(**values))
            await session.commit()

    async def tick(self) -> None:
        """Every pass the scheduler makes over representative families."""
        await push_pending_limits(self.Session, self.panel)
        await settle_logins(self.Session)
        with patch("app.services.representative_cascade.sync_shop_bots", AsyncMock()):
            self.assertEqual(await settle_children(self.Session), [])

    async def staff(self) -> dict:
        async with self.Session() as session:
            principal = await get_principal(session, self.parent.principal_id)
            return await attach_family_rights(session, attach_org_principal_fields({"role": "principal"}, principal))

    async def sell(self, member: Member) -> None:
        async with self.Session() as session:
            await hold_create_volume(session, shop_id=member.shop_id, data_limit=GB, key=member.pg_username, audience="admin")


class UntouchedTests(EarlierCase):
    async def assert_untouched(self) -> None:
        self.assertEqual(self.panel.writes, [])
        for member in (self.capped, self.free):
            await self.sell(member)
        async with self.Session() as session:
            rows = await session.scalars(select(ResellerProfile))
            self.assertTrue(all(row.is_active and row.allow_pg_panel_access is not False for row in rows))

    async def test_the_scheduler_changes_nothing_in_any_state_of_the_parent(self) -> None:
        now = datetime.now(timezone.utc)
        await self.tick()
        await self.assert_untouched()
        await self.set(PgAdminSubscription, PgAdminSubscription.pg_username == "rep",
                       expires_at=now - timedelta(days=30), access_status="expired")
        await self.tick()
        await self.assert_untouched()
        await self.set(ResellerProfile, ResellerProfile.id == self.parent.profile_id, billing_suspended_at=now)
        await self.tick()
        await self.assert_untouched()

    async def test_logins_stay_open_below_a_disabled_parent_and_for_a_disabled_child(self) -> None:
        for member in (self.capped, self.parent):
            await self.set(OrgPrincipal, OrgPrincipal.id == member.principal_id, status="disabled")
        await self.tick()
        await self.assert_untouched()

    async def test_the_parents_own_limit_is_not_lowered(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await shares_passed_on(session, "rep"), NOTHING)
            await sync_pg_capacity_from_sub(session, await get_subscription(session, "rep"))
        self.assertEqual(self.panel.gb("rep"), 200)

    async def test_they_still_buy_from_the_platform(self) -> None:
        async with self.Session() as session:
            await assert_buys_from_the_platform(session, await session.get(ResellerProfile, self.capped.profile_id))

    async def test_only_active_ones_count_for_the_parent(self) -> None:
        async with self.Session() as session:
            await recount_now(session, self.parent.shop_id)
            # The parent itself used 120.
            self.assertEqual(await committed_bytes(session, self.parent.shop_id), (120 + 50) * GB)
        await self.set(OrgPrincipal, OrgPrincipal.id == self.capped.principal_id, status="disabled")
        async with self.Session() as session:
            self.assertEqual(await committed_bytes(session, self.parent.shop_id), 120 * GB)

    async def test_turning_one_on_again_needs_room_in_the_parent(self) -> None:
        # Its volume was free for the parent meanwhile, so the same volume must not be sold twice.
        staff, pid = await self.staff(), self.capped.principal_id
        await self.set(OrgPrincipal, OrgPrincipal.id == pid, status="disabled")
        # The parent used 120 of its 200, so 30 more leave exactly the 50 of the sub-representative.
        self.panel.add_customer("rep", 1, gb=31)
        async with self.Session() as session:
            with self.assertRaises(PrincipalLifecycleError):
                await desk.switch_child(session, staff, pid, on=True)
        self.panel.customer(1)["data_limit"] = 30 * GB
        async with self.Session() as session:
            with patch("app.services.volume_count.RECOUNT_GAP", timedelta(0)):
                await desk.switch_child(session, staff, pid, on=True)
            self.assertEqual((await get_principal(session, pid)).status, "active")

    async def test_the_list_shows_them_as_working(self) -> None:
        staff = await self.staff()
        async with self.Session() as session:
            cards = (await desk.children_page(session, staff, page=1)).cards
        self.assertEqual({c.username: (c.status[1], c.unsold_gb) for c in cards}, {"capped": ("فعال", 0), "free": ("فعال", 0)})


class FirstShareTests(EarlierCase):
    async def give(self, member: Member, gb: int) -> None:
        staff = await self.staff()
        async with self.Session() as session:
            await desk.change_share(session, staff, member.principal_id, gb=gb, users=0)

    async def test_the_first_share_moves_it_into_the_parents_package(self) -> None:
        await self.give(self.free, 30)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("free"), self.panel.gb("capped")), (170, 30, 50))

    async def test_saving_its_present_volume_is_taken_out_of_the_parent_too(self) -> None:
        await self.give(self.capped, 50)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("capped")), (150, 50))

    async def test_it_is_refused_when_the_parent_already_used_that_volume(self) -> None:
        self.panel.admins["rep"]["used_traffic"] = 180 * GB
        with self.assertRaises(ValueError):
            await self.give(self.capped, 50)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("capped"), self.panel.writes), (200, 50, []))


class CreationRightTests(EarlierCase):
    async def switches(self) -> dict[str, bool | None]:
        async with self.Session() as session:
            rows = await session.execute(select(ResellerProfile.pg_admin_username, ResellerProfile.can_create_children))
            return {str(name): value for name, value in rows}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel.roles[7] = {"id": 7, "name": "old", "is_owner": False, "permissions": {"admins": {"create": True}}}
        async with self.Session() as session:
            for name, role_id in (("could", 7), ("could_not", 5), ("closed", 7)):
                self.panel.add(name)
                self.panel.admins[name]["role"] = {"id": role_id}
                await add_member(session, name)
            await session.commit()
        self.panel.admins["free"]["role"] = {"id": 7}
        await self.set(ResellerProfile, ResellerProfile.pg_admin_username != "rep", can_create_children=None)
        await self.set(ResellerProfile, ResellerProfile.pg_admin_username == "closed", allow_pg_panel_access=False)

    async def test_whoever_could_create_before_still_can(self) -> None:
        await settle_creation_rights(self.Session, self.panel)
        self.assertEqual(await self.switches(), {
            "rep": True, "could": True, "could_not": False, "closed": False, "capped": False, "free": False,
        })
        self.assertEqual(await settle_creation_rights(self.Session, self.panel), 0)

    async def test_a_silent_panel_leaves_it_undecided(self) -> None:
        with patch.object(self.panel, "get_admins", AsyncMock(side_effect=OSError)), self.assertRaises(OSError):
            await settle_creation_rights(self.Session, self.panel)
        self.assertIsNone((await self.switches())["could"])
