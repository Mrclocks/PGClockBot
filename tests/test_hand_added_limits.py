"""Volume and users added to a representative on the panel by hand are kept, counted and never priced."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import BotUser, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.hand_added import HandAdded, LiveLimits, PgCapacityUnreadable, limits_with, read_hand_added
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import (
    VOLUME_WOULD_BE_ZERO,
    admin_adjust_reseller_subscription,
    compute_renew_invoice,
    get_subscription,
    renew_subscription,
)
from app.services.provision_gate import ProvisionError, hold_create_volume
from app.services.representative_limits import push_pending_limits
from app.services.representative_share_changes import load_family, take_back_unsold
from app.services.representative_shares import Share, ShareError
from app.services.reseller_capacity import buy_extra_gb
from app.services.reseller_package import package_overview, renew_package
from app.services.volume_allocation import ceiling_bytes_for_profile, gated_allocations
from app.services.volume_count import recount_now
from tests.test_representative_shares import FamilyCase as _FamilyCase

TIMEOUT = PasarGuardError("timeout")
REFUSED = PasarGuardError("no", 403)


class HandAddedCase(_FamilyCase):
    """A 100 GB / 10 user package, with room for one sub-representative."""

    parent_gb, parent_users = 100, 10

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            plan = ResellerPlan(
                name="p", price=1000, renew_price=1000, duration_days=30, included_gb=100, included_users=10,
                plan_kind="subscription", billing_mode="fixed", allow_buy_extra=True, extra_gb_price=10, extra_user_price=5,
            )
            session.add(plan)
            await session.flush()
            self.plan_id = int(plan.id)
            sub = await get_subscription(session, "rep")
            sub.plan_id = self.plan_id
            (await session.get(ResellerProfile, self.parent.profile_id)).plan_id = self.plan_id
            (await session.get(BotUser, self.parent.shop_id)).wallet_balance = 100_000
            await session.commit()

    def by_hand(self, name: str, *, gb: int | None = None, users: int | None = None) -> None:
        if gb is not None:
            self.panel.admins[name]["data_limit"] = gb * GB
        if users is not None:
            self.panel.admins[name]["permission_overrides"] = {"max_users": users}

    async def renew(self, plan_id: int | None = None, **kwargs) -> dict:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            plan = await session.get(ResellerPlan, plan_id or self.plan_id)
            payer = await session.get(BotUser, self.parent.shop_id)
            return await renew_subscription(session, sub=sub, plan=plan, payer=payer, **kwargs)

    async def adjust(self, gb: int, member=None) -> dict:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, (member or self.parent).profile_id)
            return await admin_adjust_reseller_subscription(session, profile, extra_gb=gb)

    async def buy_gb(self, gb: int) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            await buy_extra_gb(
                session, user=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id),
                plan=await session.get(ResellerPlan, self.plan_id), gb=gb, generation=int(sub.renew_generation or 0),
            )

    async def wallet(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(BotUser.wallet_balance).where(BotUser.id == self.parent.shop_id)))

    async def ceiling_gb(self, member) -> float:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, member.profile_id)
            return (await ceiling_bytes_for_profile(session, profile) or 0) / GB

    def limits(self, name: str) -> tuple[int, int]:
        return self.panel.gb(name), self.panel.users(name)


class RenewalTests(HandAddedCase):
    async def test_hand_added_volume_and_users_survive_renewals_and_cost_nothing(self) -> None:
        self.by_hand("rep", gb=150, users=25)
        for _period in range(3):
            await self.renew()
        self.assertEqual(self.limits("rep"), (150, 25))
        self.assertEqual(await self.wallet(), 100_000 - 3 * 1000)
        self.assertEqual(await self.total("rep"), Share(100, 10))

    async def test_the_new_period_can_be_sold_at_once_though_a_count_was_just_made(self) -> None:
        self.panel.admins["rep"]["used_traffic"] = 90 * GB
        async with self.Session() as session:
            await recount_now(session, self.parent.shop_id)
            with self.assertRaises(ProvisionError):
                await hold_create_volume(session, shop_id=self.parent.shop_id, data_limit=50 * GB, key="before")
        await self.renew()
        async with self.Session() as session:
            self.assertIsNotNone(
                await hold_create_volume(session, shop_id=self.parent.shop_id, data_limit=50 * GB, key="after")
            )

    async def test_a_part_of_a_gigabyte_is_kept_to_the_byte(self) -> None:
        self.panel.admins["rep"]["data_limit"] = 150 * GB + 7
        await self.renew()
        self.assertEqual(self.panel.admins["rep"]["data_limit"], 150 * GB + 7)

    async def test_moving_to_another_package_keeps_it_too(self) -> None:
        self.by_hand("rep", gb=150, users=25)
        async with self.Session() as session:
            bigger = ResellerPlan(
                name="big", price=2000, duration_days=30, included_gb=300, included_users=40,
                plan_kind="subscription", billing_mode="fixed",
            )
            session.add(bigger)
            await session.commit()
        await self.renew(int(bigger.id), moving=True)
        self.assertEqual(self.limits("rep"), (350, 55))

    async def test_a_limit_lowered_by_hand_is_whole_again_in_the_period_that_was_paid_for(self) -> None:
        self.by_hand("rep", gb=60, users=5)
        await self.renew()
        self.assertEqual(self.limits("rep"), (100, 10))

    async def test_a_lost_limit_is_not_read_as_unlimited(self) -> None:
        self.panel.admins["rep"].update(data_limit=None, permission_overrides=None)
        self.assertEqual(await self.ceiling_gb(self.parent), 100)
        await self.renew()
        self.assertEqual(self.limits("rep"), (100, 10))

    async def test_a_silent_panel_stops_the_renewal_before_the_charge(self) -> None:
        self.by_hand("rep", gb=150)
        self.panel.unreadable.add("rep")
        with self.assertRaises(PgCapacityUnreadable):
            await self.renew()
        self.assertEqual(await self.wallet(), 100_000)
        async with self.Session() as session:
            self.assertEqual(int((await get_subscription(session, "rep")).renew_generation or 0), 0)

    async def test_a_refused_renewal_returns_the_money_and_leaves_the_limit(self) -> None:
        self.by_hand("rep", gb=150)
        self.panel.refuse["rep"] = REFUSED
        with self.assertRaises(ValueError):
            await self.renew()
        self.assertEqual((await self.wallet(), self.panel.gb("rep")), (100_000, 150))

    async def test_an_unanswered_write_of_a_smaller_package_is_repeated_and_not_read_as_a_gift(self) -> None:
        async with self.Session() as session:
            smaller = ResellerPlan(
                name="small", price=500, duration_days=30, included_gb=40, included_users=4,
                plan_kind="subscription", billing_mode="fixed",
            )
            session.add(smaller)
            await session.commit()
        self.panel.refuse["rep"] = TIMEOUT
        self.assertTrue((await self.renew(int(smaller.id), moving=True))["warnings"])
        self.panel.refuse.clear()
        self.assertEqual(self.limits("rep"), (100, 10))
        self.assertEqual(await self.ceiling_gb(self.parent), 40)
        async with self.Session() as session:
            self.assertEqual(await read_hand_added(session, self.panel, "rep"), HandAdded())
        self.assertEqual(await push_pending_limits(self.Session, self.panel), ["rep"])
        self.assertEqual(self.limits("rep"), (40, 4))
        await self.renew(int(smaller.id))
        self.assertEqual(self.limits("rep"), (40, 4))

    async def test_an_unanswered_write_leaves_a_gift_alone(self) -> None:
        self.by_hand("rep", gb=150)
        self.panel.refuse["rep"] = TIMEOUT
        await self.renew()
        self.panel.refuse.clear()
        await push_pending_limits(self.Session, self.panel)
        self.assertEqual(self.panel.gb("rep"), 150)

    async def test_an_old_row_without_a_base_does_not_count_its_package_as_added(self) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            sub.base_gb = sub.base_users = 0
            await session.commit()
            self.assertEqual(await read_hand_added(session, self.panel, "rep"), HandAdded())
        await self.renew()
        self.assertEqual(self.limits("rep"), (100, 10))

    async def test_use_within_what_was_added_does_not_block_the_renewal(self) -> None:
        self.by_hand("rep", gb=150, users=25)
        self.panel.admins["rep"].update(used_traffic=130 * GB, total_users=20)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            overview = await package_overview(session, profile)
            self.assertIsNone(overview.choices[0].blocked)
            owner = await session.get(BotUser, self.parent.shop_id)
            await renew_package(
                session, owner=owner, profile=profile, plan_id=self.plan_id, generation=overview.generation,
            )
        self.assertEqual(self.limits("rep"), (150, 25))


class SaleTests(HandAddedCase):
    async def test_a_bought_extra_comes_on_top_and_only_it_is_priced(self) -> None:
        self.by_hand("rep", gb=150)
        await self.buy_gb(10)
        self.assertEqual(self.panel.gb("rep"), 160)
        async with self.Session() as session:
            sub, plan = await get_subscription(session, "rep"), await session.get(ResellerPlan, self.plan_id)
            self.assertEqual((sub.base_gb, sub.extra_gb_purchased), (100, 10))
            self.assertEqual(compute_renew_invoice(plan, sub)["total"], 1000 + 10 * 10)
        await self.renew()
        self.assertEqual(self.panel.gb("rep"), 160)

    async def test_the_ceiling_is_the_live_limit_up_and_down(self) -> None:
        for gb in (150, 40):
            self.by_hand("rep", gb=gb)
            self.assertEqual(await self.ceiling_gb(self.parent), gb)
        self.panel.unreadable.add("rep")
        self.assertEqual(await self.ceiling_gb(self.parent), 100)

    async def test_the_owners_list_uses_the_live_limit(self) -> None:
        self.by_hand("rep", gb=150)
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).allow_volume_oversell = False
            await session.commit()
            await recount_now(session, self.parent.shop_id)
            rows = {sid: ceiling // GB for sid, _sold, ceiling in await gated_allocations(session)}
            live = await gated_allocations(session, admins=await self.panel.get_admins())
        self.assertEqual(rows[self.parent.shop_id], 100)
        self.assertEqual({sid: ceiling // GB for sid, _sold, ceiling in live}[self.parent.shop_id], 150)


class OwnerAdjustmentTests(HandAddedCase):
    async def test_added_volume_is_a_gift_that_stays_and_is_not_priced(self) -> None:
        self.assertEqual((await self.adjust(20))["total_gb"], 120)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.wallet()), (120, 99_000))
        self.assertEqual(await self.total("rep"), Share(100, 10))

    async def test_a_reduction_takes_the_gift_before_what_was_sold(self) -> None:
        self.by_hand("rep", gb=120)
        await self.adjust(-15)
        self.assertEqual((self.panel.gb("rep"), (await self.total("rep")).gb), (105, 100))
        await self.adjust(-15)
        self.assertEqual((self.panel.gb("rep"), (await self.total("rep")).gb), (90, 90))
        with self.assertRaisesRegex(ValueError, VOLUME_WOULD_BE_ZERO):
            await self.adjust(-90)

    async def test_a_refused_write_changes_nothing(self) -> None:
        self.panel.refuse["rep"] = REFUSED
        with self.assertRaises(ValueError):
            await self.adjust(-15)
        self.assertEqual((await self.total("rep")).gb, 100)

    async def test_the_user_cap_is_left_alone(self) -> None:
        self.by_hand("rep", users=5)
        await self.adjust(20)
        self.assertEqual(self.limits("rep"), (120, 5))


class FamilyTests(HandAddedCase):
    async def _family(self) -> None:
        await self.set_share(40, 4)
        self.assertEqual((self.limits("rep"), self.limits("sub")), ((60, 6), (40, 4)))

    async def test_gifts_of_both_survive_the_parents_renewal(self) -> None:
        await self._family()
        self.by_hand("rep", gb=80, users=9)
        self.by_hand("sub", gb=70, users=6)
        await self.renew()
        self.assertEqual((self.limits("rep"), self.limits("sub")), ((80, 9), (70, 6)))

    async def test_a_new_share_moves_only_the_share(self) -> None:
        await self._family()
        self.by_hand("rep", gb=80, users=9)
        self.by_hand("sub", gb=60, users=6)
        await self.set_share(50, 5)
        self.assertEqual((self.limits("rep"), self.limits("sub")), ((70, 8), (70, 7)))

    async def test_the_owners_change_of_a_child_keeps_its_gift(self) -> None:
        await self._family()
        self.by_hand("sub", gb=60)
        self.assertEqual((await self.adjust(5, self.child))["total_gb"], 65)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (55, 65))

    async def test_a_parents_gift_can_be_passed_on_and_no_more(self) -> None:
        self.by_hand("rep", gb=150, users=25)
        with self.assertRaises(ShareError):
            await self.set_share(150, 20)
        await self.set_share(140, 20)
        self.assertEqual((self.limits("rep"), self.limits("sub")), ((10, 5), (140, 20)))
        await self.renew()
        self.assertEqual((self.limits("rep"), self.limits("sub")), ((10, 5), (140, 20)))

    async def test_taking_back_counts_the_gift_as_cover_for_what_was_sold(self) -> None:
        await self._family()
        self.by_hand("sub", gb=60)
        await self.sell(self.child, 45, used_gb=0)
        async with self.Session() as session:
            family = await load_family(session, self.child.principal_id)
            result = await take_back_unsold(session, family, pg=self.panel)
        self.assertEqual((result.share.gb, self.panel.gb("sub"), self.panel.gb("rep")), (25, 45, 75))

    async def test_a_split_the_panel_has_not_confirmed_is_not_read_as_a_gift(self) -> None:
        await self._family()
        self.panel.refuse["rep"] = TIMEOUT
        await self.set_share(50, 5)
        async with self.Session() as session:
            self.assertEqual(await read_hand_added(session, self.panel, "rep"), HandAdded())
        self.assertEqual(await self.ceiling_gb(self.parent), 50)
        self.panel.refuse.clear()
        await self.set_share(45, 5)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (55, 45))

    async def test_another_family_is_not_touched(self) -> None:
        self.by_hand("rep", gb=150)
        async with self.Session() as session:
            session.add(PgAdminSubscription(pg_username="other", base_gb=100))
            await session.commit()
        self.panel.add("other", gb=300)
        await self.renew()
        self.assertEqual(self.panel.gb("other"), 300)


class LimitMathTests(HandAddedCase):
    async def test_an_unlimited_package_stays_unlimited(self) -> None:
        self.assertEqual(limits_with(Share(0, 0), Share(5, 5), HandAdded(9 * GB, 9)), LiveLimits())
        self.assertEqual(limits_with(Share(10, 2), Share(10, 2), HandAdded()), LiveLimits(GB, 1))
