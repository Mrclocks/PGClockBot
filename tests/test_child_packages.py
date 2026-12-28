"""Packages of a representative for its sub-representatives: making them, creating from them and renewing with them."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, inspect, select, text, update

from app.db.models import BotUser, ChildPackage, OrgPrincipal, PgAdminSubscription, PlanCategory, ResellerPlan, ResellerProfile
from app.services import representative_desk as desk
from app.services.child_packages import (
    GROUP_NOT_OFFERED,
    GROUPS_GONE,
    IN_USE,
    IS_OFF,
    NOT_YOURS,
    PackageValues,
    choices_for,
    delete_package,
    own_package,
    package_list,
    save_package,
    switch_package,
)
from app.services.org_principals import attach_org_principal_fields, get_principal
from app.services.pasarguard import PasarGuardError
from app.services.period_refills import finish_pending_refills
from app.services.pg_admin_subscription import get_subscription, renew_subscription
from app.services.plan_categories import AUDIENCE_CHILDREN, create_category, delete_category
from app.services.principal_child_provisioning import ChildProvisionError, Level2ProvisionRequest, provision_level2_child
from app.services.principal_l2_lifecycle import PrincipalLifecycleError
from app.services.representative_child_renewal import ALREADY_DONE, PARENT_ENDED
from app.services.representative_permissions import NOT_OFFERED
from app.services.representative_rights import attach_family_rights
from app.services.representative_share_changes import NO_PERIOD, REFILL_WAITS
from app.services.representative_shares import Share, ShareError, total_of
from app.services.shop_scope import ShopScopeError
from app.services.users import delete_bot_user
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.representative_family import Member, add_member

BASIC = PackageValues(name="پایه", gb=50, users=10, duration_days=30, price=100_000)


class PackageCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        self.panel.groups = {1: "عمومی", 2: "ویژه", 3: "گیم"}
        self.told = AsyncMock()
        patches = [patch(f"app.services.{m}.get_pg", return_value=self.panel)
                   for m in ("pasarguard", "representative_desk", "child_packages")]
        patches.append(patch("app.services.child_change_notices.notify_shop", self.told))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            plan = ResellerPlan(name="پلن", included_gb=200, included_users=100, duration_days=30, price=0, is_active=True)
            session.add(plan)
            await session.flush()
            self.parent = await add_member(session, "rep", gb=200, users=100, can_create_children=True)
            self.other = await add_member(session, "other", gb=200, can_create_children=True)
            await session.execute(
                update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep").values(
                    plan_id=plan.id, expires_at=datetime.now(timezone.utc) + timedelta(days=20),
                    created_at=datetime.now(timezone.utc) - timedelta(days=60),
                )
            )
            await session.commit()
        self.panel.add("rep", gb=200, users=100)
        self.panel.add("other", gb=200)

    async def staff(self, member: Member | None = None) -> dict:
        member = member or self.parent
        async with self.Session() as session:
            principal = await get_principal(session, member.principal_id)
            return await attach_family_rights(session, attach_org_principal_fields(
                {"role": "principal", "username": member.pg_username, "reseller_id": member.shop_id, "bot_user_id": member.shop_id, "reseller_profile_id": member.profile_id}, principal
            ))

    async def package(self, values: PackageValues = BASIC, member: Member | None = None, package_id: int | None = None) -> int:
        staff = await self.staff(member)
        async with self.Session() as session:
            return int((await save_package(session, staff, values, package_id=package_id)).id)

    async def create(self, package_id: int, name: str = "sub_one", member: Member | None = None) -> int:
        staff = await self.staff(member)
        async with self.Session() as session:
            result = await provision_level2_child(
                session, staff, Level2ProvisionRequest(pg_username=name, idempotency_key=name, package_id=package_id)
            )
            return int(result.principal.id)

    async def renew(self, child: int, package_id: int, generation: int, member: Member | None = None, **extra):
        staff = await self.staff(member)
        async with self.Session() as session:
            return await desk.renew(session, staff, child, package_id=package_id, generation=generation, **extra)

    async def renew_parent(self) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            await renew_subscription(
                session, sub=sub, plan=await session.get(ResellerPlan, sub.plan_id), payer=None, charge_wallet=False
            )
            await session.commit()

    async def sub(self, name: str = "sub_one") -> PgAdminSubscription:
        async with self.Session() as session:
            return await get_subscription(session, name)

    async def shop(self, name: str = "sub_one") -> ResellerProfile:
        async with self.Session() as session:
            return await session.scalar(select(ResellerProfile).where(ResellerProfile.pg_admin_username == name))


class SaveTests(PackageCase):
    async def test_a_package_belongs_to_the_representative_who_made_it(self) -> None:
        mine = await self.package()
        async with self.Session() as session:
            self.assertEqual([p.id for p in (await package_list(session, await self.staff())).packages], [mine])
            other = await self.staff(self.other)
            self.assertEqual((await package_list(session, other)).packages, [])
            for work in (
                own_package(session, other, mine), switch_package(session, other, mine, on=False),
                delete_package(session, other, mine), save_package(session, other, BASIC, package_id=mine),
            ):
                with self.assertRaisesRegex(ShareError, NOT_YOURS):
                    await work

    async def test_somebody_without_the_right_makes_none(self) -> None:
        async with self.Session() as session:
            plain = await add_member(session, "plain", can_create_children=False)
            await session.commit()
        for member in (plain,):
            with self.assertRaises(PermissionError):
                await self.package(member=member)
        async with self.Session() as session:
            with self.assertRaises(PermissionError):
                await package_list(session, {"role": "admin"})

    async def test_wrong_numbers_are_refused(self) -> None:
        for change in (
            {"name": "  "}, {"name": "x" * 129}, {"gb": 0}, {"gb": True}, {"users": -1}, {"price": -5},
            {"price": 3_000_000_000}, {"duration_days": 4000}, {"description": "x" * 256},
        ):
            with self.subTest(change), self.assertRaises(ShareError):
                await self.package(PackageValues(**({"name": "پایه", "gb": 50} | change)))

    async def test_only_own_groups_and_permissions_go_in(self) -> None:
        self.panel.roles[5]["access"] = {"allowed_group_ids": [1, 2]}
        with self.assertRaisesRegex(ShareError, GROUP_NOT_OFFERED):
            await self.package(PackageValues(name="الف", gb=5, group_ids=(1, 3)))
        with self.assertRaisesRegex(ShareError, NOT_OFFERED):
            await self.package(PackageValues(name="الف", gb=5, permissions=("resellers",)))
        limited = await self.package(PackageValues(name="الف", gb=5, group_ids=(1,), permissions=("orders",)))
        async with self.Session() as session:
            staff = await self.staff()
            choices = await choices_for(session, staff, await own_package(session, staff, limited))
        self.assertEqual([c.id for c in choices.groups.choices if c.chosen], [1])
        self.assertEqual(choices.permissions.chosen, {"orders", "dashboard"})

    async def test_every_own_group_ticked_means_all_also_later(self) -> None:
        everything = await self.package(PackageValues(name="همه", gb=5, group_ids=(1, 2, 3)))
        async with self.Session() as session:
            self.assertIsNone((await session.get(ChildPackage, everything)).pg_group_ids)

    async def test_a_category_is_the_representatives_own(self) -> None:
        staff = await self.staff()
        async with self.Session() as session:
            category = await create_category(session, staff, name="طلایی", audience=AUDIENCE_CHILDREN)
            foreign = await create_category(session, await self.staff(self.other), name="ب", audience=AUDIENCE_CHILDREN)
            customers = await create_category(session, staff, name="مشتری")
            with self.assertRaises(ShopScopeError):
                await create_category(session, {"role": "admin", "username": "owner", "is_owner": True}, name="x", audience=AUDIENCE_CHILDREN)
        package = await self.package(PackageValues(name="الف", gb=5, category_id=category.id))
        for wrong in (foreign.id, customers.id):
            with self.assertRaises(ValueError):
                await self.package(PackageValues(name="الف", gb=5, category_id=wrong))
        async with self.Session() as session:
            await delete_category(session, staff, category.id)
            self.assertIsNone((await session.get(ChildPackage, package)).category_id)
            self.assertIsNotNone(await session.get(PlanCategory, customers.id))

    async def test_a_package_somebody_has_is_switched_off_not_deleted(self) -> None:
        package = await self.package()
        child = await self.create(package)
        staff = await self.staff()
        async with self.Session() as session:
            with self.assertRaisesRegex(ShareError, IN_USE):
                await delete_package(session, staff, package)
            self.assertEqual((await package_list(session, staff)).holders, {package: 1})
            await switch_package(session, staff, package, on=False)
        with self.assertRaisesRegex(ChildProvisionError, IS_OFF):
            await self.create(package, "sub_two")
        self.assertEqual((await self.renew(child, package, 1)).share.gb, 50)


class CreateTests(PackageCase):
    async def test_the_package_decides_volume_time_groups_and_permissions(self) -> None:
        package = await self.package(PackageValues(
            name="پایه", gb=50, users=10, duration_days=30, group_ids=(1,), permissions=("orders",),
        ))
        await self.create(package)
        sub, shop = await self.sub(), await self.shop()
        self.assertEqual((total_of(sub), sub.child_package_id), (Share(50, 10), package))
        self.assertAlmostEqual((sub.expires_at - datetime.now(timezone.utc)).total_seconds(), 30 * 86400, delta=60)
        self.assertEqual(self.panel.allowed("sub_one"), [1])
        self.assertEqual(set(shop.web_permissions.split(",")), {"orders", "dashboard"})
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub_one")), (150, 50))

    async def test_a_narrowed_parent_gives_only_what_it_still_has(self) -> None:
        package = await self.package(PackageValues(name="پایه", gb=5, users=1, group_ids=(1, 2), permissions=("orders", "plans")))
        self.panel.roles[5]["access"] = {"allowed_group_ids": [2, 3]}
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == self.parent.profile_id)
                                  .values(web_permissions="dashboard,orders"))
            await session.commit()
        await self.create(package)
        self.assertEqual(self.panel.allowed("sub_one"), [2])
        self.assertEqual(set((await self.shop()).web_permissions.split(",")), {"orders", "dashboard"})

    async def test_nothing_is_made_when_none_of_the_groups_is_left(self) -> None:
        package = await self.package(PackageValues(name="پایه", gb=5, group_ids=(1,)))
        self.panel.roles[5]["access"] = {"allowed_group_ids": [3]}
        with self.assertRaisesRegex(ChildProvisionError, GROUPS_GONE):
            await self.create(package)
        self.assertNotIn("sub_one", self.panel.admins)

    async def test_a_package_larger_than_the_free_room_or_of_another_shop_is_refused(self) -> None:
        big = await self.package(PackageValues(name="بزرگ", gb=500, users=5))
        foreign = await self.package(member=self.other)
        for package in (big, foreign):
            with self.assertRaises(ChildProvisionError):
                await self.create(package)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).where(OrgPrincipal.depth == 2)), 0)


class RenewTests(PackageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.basic = await self.package()
        self.child = await self.create(self.basic)
        self.told.reset_mock()

    def use(self, gb: int, name: str = "sub_one") -> None:
        self.panel.admins[name]["used_traffic"] = gb * 1024**3

    async def test_time_goes_on_and_the_volume_comes_out_of_the_free_room(self) -> None:
        before = (await self.sub()).expires_at
        self.use(40)
        done = await self.renew(self.child, self.basic, 1)
        self.assertEqual((done.share, done.applied), (Share(90, 10), True))
        self.assertEqual(done.ends_at, before + timedelta(days=30))
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub_one")), (110, 90))
        self.told.assert_awaited_once()

    async def test_the_same_form_renews_once_also_at_the_same_moment(self) -> None:
        self.use(40)
        answers = await asyncio.gather(
            self.renew(self.child, self.basic, 1), self.renew(self.child, self.basic, 1), return_exceptions=True
        )
        refused = [a for a in answers if isinstance(a, ShareError)]
        self.assertEqual([str(a) for a in refused], [ALREADY_DONE])
        self.assertEqual((await self.sub()).renew_generation, 2)
        with self.assertRaisesRegex(ShareError, ALREADY_DONE):
            await self.renew(self.child, self.basic, 1)

    async def test_no_free_room_refuses_and_changes_nothing(self) -> None:
        self.use(40)
        self.use(130, "rep")
        before = await self.sub()
        with self.assertRaisesRegex(ShareError, "حجم آزاد"):
            await self.renew(self.child, self.basic, 1)
        after = await self.sub()
        self.assertEqual((after.expires_at, after.renew_generation, total_of(after)),
                         (before.expires_at, 1, total_of(before)))

    async def test_the_volume_of_the_old_period_goes_back_at_the_parents_renewal(self) -> None:
        self.use(40)
        await self.renew(self.child, self.basic, 1)
        await self.renew_parent()
        self.assertEqual(self.panel.admins["sub_one"]["used_traffic"], 0)
        self.assertEqual(total_of(await self.sub()), Share(50, 10))
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub_one")), (150, 50))

    async def test_what_was_added_by_hand_stays_when_the_period_volume_ends(self) -> None:
        self.use(40)
        await self.renew(self.child, self.basic, 1)
        for name in ("rep", "sub_one"):
            self.panel.admins[name]["data_limit"] += 7 * 1024**3
        await self.renew_parent()
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub_one")), (157, 57))

    async def test_after_the_parents_renewal_only_time_is_added(self) -> None:
        self.use(40)
        await self.renew_parent()
        self.assertEqual((await self.renew(self.child, self.basic, 1)).share, Share(50, 10))
        self.use(10)
        # The second one in the same period of the parent brings volume again.
        self.assertEqual((await self.renew(self.child, self.basic, 2)).share, Share(60, 10))

    async def test_a_lost_reset_keeps_the_volume_until_it_is_confirmed(self) -> None:
        self.use(40)
        await self.renew(self.child, self.basic, 1)
        real = self.panel.reset_admin_usage

        async def fails(username: str):
            if username == "sub_one":
                raise PasarGuardError("timeout")
            return await real(username)

        with patch.object(self.panel, "reset_admin_usage", fails):
            await self.renew_parent()
        self.assertEqual((total_of(await self.sub()).gb, self.panel.gb("sub_one")), (90, 90))
        staff = await self.staff()
        async with self.Session() as session:
            with self.assertRaisesRegex(ShareError, REFILL_WAITS):
                await desk.change_share(session, staff, self.child, gb=50, users=10, period_gb=60)
        await finish_pending_refills(self.Session, self.panel)
        self.assertEqual(total_of(await self.sub()).gb, 50)

    async def test_an_ended_one_works_again_and_its_time_starts_now(self) -> None:
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "sub_one")
                                  .values(expires_at=datetime.now(timezone.utc) - timedelta(days=9), expired_at=func.now()))
            await session.commit()
        done = await self.renew(self.child, self.basic, 1)
        self.assertAlmostEqual((done.ends_at - datetime.now(timezone.utc)).total_seconds(), 30 * 86400, delta=60)
        sub = await self.sub()
        self.assertEqual((sub.expired_at, sub.warn_sent_at, sub.access_status), (None, None, "active"))

    async def test_another_package_brings_its_groups_and_permissions(self) -> None:
        special = await self.package(PackageValues(
            name="ویژه", gb=80, users=20, duration_days=0, group_ids=(2,), permissions=("orders",),
        ))
        done = await self.renew(self.child, special, 1)
        self.assertEqual((done.share, done.ends_at), (Share(80, 20), None))
        self.assertEqual(self.panel.allowed("sub_one"), [2])
        self.assertEqual(set((await self.shop()).web_permissions.split(",")), {"orders", "dashboard"})

    async def test_the_same_package_leaves_what_was_set_by_hand(self) -> None:
        staff = await self.staff()
        async with self.Session() as session:
            await desk.change_groups(session, staff, self.child, [3])
        await self.renew(self.child, self.basic, 1)
        self.assertEqual(self.panel.allowed("sub_one"), [3])

    async def test_strangers_and_foreign_packages_are_refused(self) -> None:
        foreign = await self.package(member=self.other)
        with self.assertRaisesRegex(ShareError, NOT_YOURS):
            await self.renew(self.child, foreign, 1)
        with self.assertRaises(PrincipalLifecycleError):
            await self.renew(self.child, foreign, 1, member=self.other)
        for wrong in (True, "1", None):
            with self.assertRaisesRegex(ShareError, NOT_YOURS):
                await self.renew(self.child, wrong, 1)

    async def test_an_ended_parent_cannot_renew_anybody(self) -> None:
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep")
                                  .values(expires_at=datetime.now(timezone.utc) - timedelta(days=1)))
            await session.commit()
        with self.assertRaisesRegex(ShareError, PARENT_ENDED):
            await self.renew(self.child, self.basic, 1)

    async def test_volume_for_this_period_is_its_own_number_in_the_share_form(self) -> None:
        staff = await self.staff()
        async with self.Session() as session:
            await desk.change_share(session, staff, self.child, gb=50, users=10, period_gb=30)
            card = await desk.child_card(session, await desk.managed_family(session, staff, self.child))
            self.assertEqual((card.share.gb, card.fixed_gb, card.period_gb), (80, 50, 30))
            # A form that knows nothing of it leaves it alone.
            await desk.change_share(session, staff, self.child, gb=40, users=10)
            self.assertEqual(total_of(await get_subscription(session, "sub_one")).gb, 70)
            self.use(45)
            await desk.take_back(session, staff, self.child)
            card = await desk.child_card(session, await desk.managed_family(session, staff, self.child))
            self.assertEqual((card.fixed_gb, card.period_gb), (40, 6))

    async def test_a_representative_that_pays_per_use_has_no_period_volume(self) -> None:
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == self.parent.profile_id)
                                  .values(billing_mode="payg"))
            await session.commit()
        staff = await self.staff()
        async with self.Session() as session:
            with self.assertRaisesRegex(ShareError, NO_PERIOD):
                await desk.change_share(session, staff, self.child, gb=50, users=10, period_gb=30)


class OwnerRemovalTests(PackageCase):
    async def test_an_account_with_packages_can_still_be_deleted(self) -> None:
        package_id = await self.package(member=self.other)
        async with self.Session() as session:
            await delete_bot_user(session, self.other.shop_id, delete_pg_services=False, delete_pg_admin=False)
        async with self.Session() as session:
            self.assertIsNone(await session.get(ChildPackage, package_id))
            self.assertIsNone(await session.get(BotUser, self.other.shop_id))


class MigrationTests(unittest.TestCase):
    def test_sub_representatives_stay_and_it_runs_twice(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0216_child_packages.py"
        spec = importlib.util.spec_from_file_location("migration_0216", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        try:
            with engine.begin() as conn:
                for table in ("bot_users", "plan_categories", "pg_admin_subscriptions"):
                    conn.execute(text(f"CREATE TABLE {table} (id integer primary key)"))
                conn.execute(text("INSERT INTO pg_admin_subscriptions VALUES (1)"))
                with Operations.context(MigrationContext.configure(conn)):
                    migration.upgrade()
                    migration.upgrade()
                    self.assertEqual(
                        conn.execute(text("SELECT id, child_package_id FROM pg_admin_subscriptions")).all(), [(1, None)]
                    )
                    conn.execute(text("INSERT INTO bot_users VALUES (7)"))
                    conn.execute(text("INSERT INTO child_packages (owner_shop_id, name, gb) VALUES (7, 'a', 5)"))
                    conn.execute(text("UPDATE pg_admin_subscriptions SET child_package_id = 1"))
                    migration.downgrade()
                    migration.downgrade()
                self.assertFalse(inspect(conn).has_table("child_packages"))
                self.assertEqual(conn.execute(text("SELECT count(*) FROM pg_admin_subscriptions")).scalar_one(), 1)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
