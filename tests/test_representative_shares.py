"""A family of representatives never holds more than the parent bought."""

from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from app.db.models import BotUser, OrgPrincipal, PgAdminSubscription, ResellerPlan, ResellerProfile, UserService
from app.services.billing import GB
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import (
    PgCapacityUnreadable,
    admin_adjust_reseller_subscription,
    get_subscription,
    read_whole_capacity,
    renew_subscription,
    sync_pg_capacity_from_sub,
)
from app.services.representative_limits import push_pending_limits
from app.services.representative_share_changes import (
    NO_PACKAGE,
    PANEL_UNREADABLE,
    USERS_REQUIRED,
    load_family,
    set_child_share,
    take_back_unsold,
)
from app.services.representative_shares import Share, ShareError, limits_are_pending, total_of
from app.services.volume_allocation import ceiling_bytes_for_profile
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member
from unittest.mock import patch

TIMEOUT = PasarGuardError("timeout")


class FamilyCase(PostgresTestCase):
    parent_gb, parent_users = 200, 100

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        patcher = patch("app.services.pasarguard.get_pg", return_value=self.panel)
        patcher.start()
        self.addCleanup(patcher.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=self.parent_gb, users=self.parent_users)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=None)
            await session.commit()
        self.panel.add("rep", gb=self.parent_gb, users=self.parent_users)
        self.panel.add("sub", gb=1)

    async def set_share(self, gb: object, users: object, member: Member | None = None):
        async with self.Session() as session:
            family = await load_family(session, (member or self.child).principal_id)
            return await set_child_share(session, family, gb=gb, users=users, pg=self.panel)

    async def total(self, name: str) -> Share:
        async with self.Session() as session:
            return total_of(await get_subscription(session, name))

    async def sell(self, member: Member, gb: int, used_gb: int = 0) -> None:
        async with self.Session() as session:
            buyer = BotUser(telegram_id=member.shop_id * 1000 + gb, role="user", referral_code=f"b{member.shop_id}-{gb}")
            session.add(buyer)
            await session.flush()
            session.add(UserService(
                bot_user_id=buyer.id, pg_username=f"u{buyer.id}", shop_id=member.shop_id, quota_data_limit_bytes=gb * GB,
            ))
            await session.commit()
            self.panel.add_customer(member.pg_username, buyer.id, gb=gb, used_gb=used_gb)


class SetShareTests(FamilyCase):
    async def test_a_share_moves_from_the_parent_to_the_child(self) -> None:
        result = await self.set_share(50, 20)
        self.assertTrue(result.applied)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (150, 50))
        self.assertEqual((self.panel.users("rep"), self.panel.users("sub")), (80, 20))
        self.assertEqual(await self.total("rep"), Share(200, 100))

    async def test_the_family_never_holds_more_than_the_parent_bought(self) -> None:
        self.panel.highest_family_gb = 0
        await self.set_share(120, 20)
        await self.set_share(30, 60)
        await self.set_share(150, 5)
        # 201 is the starting state: the seed admin of the child had 1 GB besides the parent's 200.
        self.assertLessEqual(self.panel.highest_family_gb, 201)
        self.assertEqual(self.panel.gb("rep") + self.panel.gb("sub"), 200)
        self.assertEqual(self.panel.users("rep") + self.panel.users("sub"), 100)

    async def test_what_the_parent_sold_or_used_cannot_be_passed_on(self) -> None:
        await self.sell(self.parent, 90)
        with self.assertRaisesRegex(ShareError, "۱۱۰"):
            await self.set_share(111, 10)
        self.panel.customers[0]["used_traffic"] = 90 * GB
        self.panel.admins["rep"]["used_traffic"] = 150 * GB
        with self.assertRaisesRegex(ShareError, "۴۹"):
            await self.set_share(50, 10)
        self.assertTrue((await self.set_share(49, 10)).applied)
        self.assertGreater(self.panel.admins["rep"]["data_limit"], self.panel.admins["rep"]["used_traffic"])

    async def test_users_are_required_and_limited_like_volume(self) -> None:
        with self.assertRaisesRegex(ShareError, USERS_REQUIRED[:20]):
            await self.set_share(10, 0)
        self.panel.admins["rep"]["total_users"] = 70
        with self.assertRaisesRegex(ShareError, "۳۰"):
            await self.set_share(10, 31)

    async def test_bad_numbers_are_refused(self) -> None:
        for gb, users in ((0, 5), (-1, 5), (True, 5), (1.5, 5), ("5", 5), (10**9, 5), (5, -1), (5, True), (5, 10**9)):
            with self.subTest(gb=gb, users=users), self.assertRaises(ShareError):
                await self.set_share(gb, users)

    async def test_a_child_cannot_be_lowered_below_what_it_sold_or_used(self) -> None:
        await self.set_share(100, 40)
        await self.sell(self.child, 60)
        self.panel.admins["sub"].update(total_users=30)
        with self.assertRaisesRegex(ShareError, "۶۰"):
            await self.set_share(59, 40)
        with self.assertRaisesRegex(ShareError, "۳۰"):
            await self.set_share(60, 29)

    async def test_take_back_leaves_what_is_sold(self) -> None:
        await self.set_share(100, 40)
        await self.sell(self.child, 60, used_gb=10)
        self.panel.admins["sub"].update(used_traffic=10 * GB, total_users=7)
        async with self.Session() as session:
            result = await take_back_unsold(session, await load_family(session, self.child.principal_id), pg=self.panel)
        self.assertEqual(result.share, Share(60, 7))
        self.assertEqual((self.panel.gb("rep"), self.panel.users("rep")), (140, 93))

    async def test_take_back_keeps_what_customers_may_still_use(self) -> None:
        """Traffic of deleted or renewed services stays on the admin, so the sold volume alone is too little."""
        await self.set_share(100, 40)
        await self.sell(self.child, 40, used_gb=5)
        self.panel.admins["sub"].update(used_traffic=30 * GB)
        async with self.Session() as session:
            result = await take_back_unsold(session, await load_family(session, self.child.principal_id), pg=self.panel)
        self.assertEqual(result.share.gb, 65)

    async def test_take_back_frees_a_cancelled_service_but_not_one_that_is_only_off(self) -> None:
        await self.set_share(100, 40)
        self.panel.admins["sub"].update(used_traffic=10 * GB)
        await self.sell(self.child, 20)
        await self.sell(self.child, 30)
        for customer in self.panel.customers:
            customer["status"] = "disabled"
        async with self.Session() as session:
            await session.execute(update(UserService).where(UserService.quota_data_limit_bytes == 30 * GB).values(
                is_cancelled=True, pg_user_id=self.panel.customers[1]["id"]))
            await session.commit()
            result = await take_back_unsold(session, await load_family(session, self.child.principal_id), pg=self.panel)
        self.assertEqual(result.share.gb, 30)

    async def test_an_unreadable_panel_changes_nothing(self) -> None:
        self.panel.unreadable.add("rep")
        with self.assertRaisesRegex(ShareError, PANEL_UNREADABLE[:20]):
            await self.set_share(10, 10)
        self.assertEqual(await self.total("sub"), Share())

    async def test_a_parent_without_a_recorded_package_cannot_pass_anything_on(self) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            sub.base_gb = 0
            await session.commit()
        with self.assertRaisesRegex(ShareError, NO_PACKAGE[:20]):
            await self.set_share(10, 10)

    async def test_two_children_at_once_cannot_share_the_same_volume(self) -> None:
        async with self.Session() as session:
            second = await add_member(session, "sub_two", parent_id=self.parent.principal_id, gb=None)
            await session.commit()
        self.panel.add("sub_two", gb=1)
        results = await asyncio.gather(
            self.set_share(150, 40), self.set_share(150, 40, second), return_exceptions=True,
        )
        self.assertEqual(sorted(isinstance(r, ShareError) for r in results), [False, True])

    async def test_a_payg_child_becomes_a_child_with_a_share(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.child.profile_id)).billing_mode = "payg"
            await session.commit()
        await self.set_share(10, 10)
        async with self.Session() as session:
            self.assertEqual((await session.get(ResellerProfile, self.child.profile_id)).billing_mode, "fixed")

    async def test_a_disabled_child_keeps_its_share_from_the_parent(self) -> None:
        await self.set_share(150, 40)
        async with self.Session() as session:
            (await session.get(OrgPrincipal, self.child.principal_id)).status = "disabled"
            await session.commit()
            await sync_pg_capacity_from_sub(session, await get_subscription(session, "rep"))
        self.assertEqual(self.panel.gb("rep"), 50)


class PanelFailureTests(FamilyCase):
    async def test_a_child_is_not_raised_until_the_parent_is_lowered(self) -> None:
        self.panel.refuse["rep"] = TIMEOUT
        result = await self.set_share(50, 20)
        self.assertFalse(result.applied)
        self.assertEqual(self.panel.gb("sub"), 1)
        async with self.Session() as session:
            self.assertTrue(await limits_are_pending(session, "rep"))
        self.panel.refuse.clear()
        await push_pending_limits(self.Session, self.panel)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (150, 50))
        async with self.Session() as session:
            self.assertFalse(await limits_are_pending(session, "rep"))

    async def test_a_lost_answer_is_settled_by_the_next_pass(self) -> None:
        self.panel.lose_answer["rep"] = TIMEOUT
        self.assertFalse((await self.set_share(50, 20)).applied)
        await push_pending_limits(self.Session, self.panel)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (150, 50))

    async def test_one_failing_family_does_not_stop_the_others(self) -> None:
        async with self.Session() as session:
            other = await add_member(session, "rep_two", gb=100, users=10)
            child = await add_member(session, "sub_two", parent_id=other.principal_id, gb=None)
            await session.commit()
        self.panel.add("rep_two", gb=100, users=10)
        self.panel.add("sub_two", gb=1)
        self.panel.refuse.update(rep=TIMEOUT, rep_two=TIMEOUT)
        await self.set_share(50, 20)
        await self.set_share(30, 5, child)
        del self.panel.refuse["rep_two"]
        self.assertEqual(await push_pending_limits(self.Session, self.panel), ["rep_two"])
        self.assertEqual(self.panel.gb("sub_two"), 30)


class ParentTotalTests(FamilyCase):
    async def _plan(self, session, gb: int, users: int) -> ResellerPlan:
        plan = ResellerPlan(
            name="p", plan_kind="subscription", billing_mode="fixed", duration_days=30, included_gb=gb,
            included_users=users, price=1000, is_active=True,
        )
        session.add(plan)
        await session.flush()
        return plan

    async def test_the_parent_sells_from_its_own_limit_and_keeps_its_total(self) -> None:
        await self.set_share(50, 20)
        async with self.Session() as session:
            self.assertEqual(await read_whole_capacity(session, "rep"), (200, 100))
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            self.assertEqual(await ceiling_bytes_for_profile(session, profile), 150 * GB)

    async def test_capacity_is_not_read_while_the_panel_lags(self) -> None:
        self.panel.refuse["rep"] = TIMEOUT
        await self.set_share(50, 20)
        async with self.Session() as session:
            with self.assertRaises(PgCapacityUnreadable):
                await read_whole_capacity(session, "rep")

    async def test_a_renewal_that_cannot_cover_the_shares_is_refused_before_the_charge(self) -> None:
        await self.set_share(150, 20)
        async with self.Session() as session:
            plan = await self._plan(session, gb=100, users=100)
            payer = await session.get(BotUser, self.parent.shop_id)
            payer.wallet_balance = 5000
            await session.commit()
            with self.assertRaisesRegex(ShareError, "زیرمجموعه"):
                await renew_subscription(session, sub=await get_subscription(session, "rep"), plan=plan, payer=payer)
            await session.rollback()
            self.assertEqual((await session.get(BotUser, self.parent.shop_id, populate_existing=True)).wallet_balance, 5000)

    async def test_a_renewal_refills_the_children_and_keeps_the_split(self) -> None:
        await self.set_share(50, 20)
        self.panel.admins["rep"]["used_traffic"] = self.panel.admins["sub"]["used_traffic"] = 40 * GB
        async with self.Session() as session:
            plan = await self._plan(session, gb=300, users=100)
            await session.commit()
            with patch("app.services.pg_admin_subscription._set_web_active_for_pg_admin"):
                await renew_subscription(
                    session, sub=await get_subscription(session, "rep"), plan=plan, payer=None, charge_wallet=False,
                )
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (250, 50))
        self.assertEqual(self.panel.admins["sub"]["used_traffic"], 0)

    async def test_the_owner_cannot_lower_a_parent_below_its_shares(self) -> None:
        await self.set_share(150, 20)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            with self.assertRaises(ShareError):
                await admin_adjust_reseller_subscription(session, profile, extra_gb=-60)

    async def test_an_owner_adjustment_of_a_child_comes_out_of_the_parent(self) -> None:
        await self.set_share(50, 20)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            await admin_adjust_reseller_subscription(session, profile, extra_gb=10)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (140, 60))
        async with self.Session() as session:
            flagged = await session.scalars(select(PgAdminSubscription.pg_username).where(
                PgAdminSubscription.limits_version != PgAdminSubscription.limits_applied_version))
            self.assertEqual(flagged.all(), [])
