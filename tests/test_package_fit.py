"""Moving a representative to another package: the whole family and the owner's own limit must fit."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from app.db.models import BotUser, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.package_fit import FamilyNeed, assert_not_a_shops_package_change, family_blocker
from app.services.pg_admin_subscription import get_subscription, renew_subscription
from app.services.reseller_package import package_overview, renew_package
from app.services.reseller_package_orders import create_package_order
from app.services.representative_shares import Share
from tests.test_representative_shares import FamilyCase

CURRENT, SMALL, BIG = 1, 2, 3


class FamilyBlockerTests(unittest.TestCase):
    def test_everything_the_family_holds_counts(self) -> None:
        need = FamilyNeed(own_users=30, sold_bytes=90 * GB, passed_on=Share(80, 45))
        self.assertIsNone(family_blocker(Share(170, 75), need))
        self.assertIsNone(family_blocker(Share(0, 0), need))
        self.assertIn("۷۵ کاربر", family_blocker(Share(170, 74), need) or "")
        self.assertIn("۱۷۰ گیگ", family_blocker(Share(169, 75), need) or "")

    def test_an_open_sub_representative_needs_a_limit_first(self) -> None:
        self.assertIn("sub", family_blocker(Share(0, 5), FamilyNeed(open_users=("sub",))) or "")
        self.assertIn("sub", family_blocker(Share(5, 0), FamilyNeed(open_volume=("sub",))) or "")
        self.assertIsNone(family_blocker(Share(0, 0), FamilyNeed(open_users=("sub",), open_volume=("sub",))))


class MoveCase(FamilyCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        settings = patch("app.config.get_settings", return_value=SimpleNamespace(pg_username="root"))
        settings.start()
        self.addCleanup(settings.stop)
        self.panel.add("root")
        async with self.Session() as session:
            session.add_all([
                ResellerPlan(id=number, name=f"p{number}", included_gb=gb, included_users=users, price=100, duration_days=30,
                             plan_kind="subscription", billing_mode="fixed", is_active=True)
                for number, gb, users in ((CURRENT, 200, 100), (SMALL, 100, 50), (BIG, 600, 300))
            ])
            await session.flush()
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            profile.plan_id, profile.allow_volume_oversell = CURRENT, False
            (await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep"))).plan_id = CURRENT
            (await session.get(BotUser, self.parent.shop_id)).wallet_balance = 1000
            await session.commit()

    async def move(self, plan_id: int) -> dict:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            return await renew_package(
                session, owner=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=plan_id,
                generation=int(sub.renew_generation or 0),
            )

    async def offered(self, plan_id: int) -> str | None:
        async with self.Session() as session:
            overview = await package_overview(session, await session.get(ResellerProfile, self.parent.profile_id))
        return next(choice.blocked for choice in overview.choices if choice.plan.id == plan_id)

    async def wallet(self) -> int:
        async with self.Session() as session:
            return int((await session.get(BotUser, self.parent.shop_id)).wallet_balance)

    async def refused(self, plan_id: int, reason: str) -> None:
        with self.assertRaisesRegex(ValueError, reason):
            await self.move(plan_id)
        self.assertEqual((await self.wallet(), await self.total("rep")), (1000, Share(200, 100)))


class SmallerPackageTests(MoveCase):
    async def test_own_users_and_a_sub_representatives_users_must_fit(self) -> None:
        await self.set_share(20, 45)
        self.panel.admins["rep"]["total_users"] = 30
        self.assertIn("۷۵ کاربر", await self.offered(SMALL) or "")
        await self.refused(SMALL, "۷۵ کاربر")

    async def test_sold_volume_and_shares_must_fit_even_when_never_counted(self) -> None:
        await self.set_share(80, 5)
        await self.sell(self.parent, 90)
        await self.refused(SMALL, "۱۷۰ گیگ")
        self.assertIn("۱۷۰ گیگ", await self.offered(SMALL) or "", "the count of the refused move is shown in the list")

    async def test_an_uncounted_shop_is_not_moved_while_the_panel_is_silent(self) -> None:
        with patch("app.services.package_fit.recount_now", return_value=False):
            await self.refused(SMALL, "خوانده نشد")

    async def test_a_shop_that_may_oversell_is_not_held_by_what_it_sold(self) -> None:
        await self.set_share(10, 5)
        await self.sell(self.parent, 150)
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).allow_volume_oversell = True
            await session.commit()
        await self.move(SMALL)
        self.assertEqual(await self.total("rep"), Share(100, 50))

    async def test_a_family_that_fits_moves_and_keeps_its_split(self) -> None:
        await self.set_share(40, 10)
        await self.sell(self.parent, 30)
        await self.move(SMALL)
        self.assertEqual((await self.total("rep"), await self.total("sub")), (Share(100, 50), Share(40, 10)))
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (60, 40))


class OwnerLimitTests(MoveCase):
    async def test_a_larger_package_needs_room_in_the_owners_own_account(self) -> None:
        self.panel.admins["root"]["data_limit"] = 500 * GB
        await self.refused(BIG, "ادمین اصلی")
        self.panel.admins["root"]["data_limit"] = 600 * GB
        await self.move(BIG)
        self.assertEqual(await self.total("rep"), Share(600, 300))

    async def test_no_order_is_made_for_a_package_without_room(self) -> None:
        self.panel.admins["root"]["data_limit"] = 500 * GB
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, "ادمین اصلی"):
                await create_package_order(
                    session, owner=await session.get(BotUser, self.parent.shop_id),
                    profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=BIG, generation=0,
                )


class DirectRenewalTests(MoveCase):
    async def test_a_sub_representative_with_a_share_has_no_package_to_renew(self) -> None:
        await self.set_share(50, 20)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, "سهم"):
                await renew_subscription(
                    session, sub=await get_subscription(session, "sub"), plan=await session.get(ResellerPlan, SMALL),
                    payer=None, charge_wallet=False,
                )
        self.assertEqual(await self.total("sub"), Share(50, 20))

    async def test_the_admins_page_renews_a_shop_but_does_not_change_its_package(self) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            await assert_not_a_shops_package_change(session, sub, await session.get(ResellerPlan, CURRENT))
            with self.assertRaises(ValueError):
                await assert_not_a_shops_package_change(session, sub, await session.get(ResellerPlan, BIG))
            staff = PgAdminSubscription(pg_username="staff", plan_id=CURRENT)
            await assert_not_a_shops_package_change(session, staff, await session.get(ResellerPlan, BIG))


if __name__ == "__main__":
    unittest.main()
