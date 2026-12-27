"""The owner's switches for a representative's own plan changes, and the days before the end it is told."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from app.db.models import BotUser, Order, ResellerProfile
from app.services.package_changes import DONE
from app.services.package_schedule import cancel_scheduled
from app.services.pg_admin_subscription import get_subscription, run_subscription_expiry_tick
from app.services.representative_plan_fields import CHANGE_KEY, END_WARN_KEY, NEXT_KEY
from app.services.representative_plan_settings import CHANGE_OFF, NEXT_OFF
from app.services.reseller_package import package_overview, renew_package
from app.services.reseller_package_orders import apply_package_order, create_package_order
from app.services.users import set_setting
from tests.test_package_fit import BIG, CURRENT, SMALL
from tests.test_package_schedule import ScheduleCase


class SwitchCase(ScheduleCase):
    async def switch(self, key: str, value: str) -> None:
        async with self.Session() as session:
            await set_setting(session, key, value)
            await session.commit()

    async def shown(self) -> dict[int, tuple[bool, bool]]:
        """Each package on the page: (can be had now, can be chosen for the next period)."""
        async with self.Session() as session:
            overview = await package_overview(session, await session.get(ResellerProfile, self.parent.profile_id))
        return {int(one.plan.id): (one.blocked is None, one.may_wait) for one in overview.choices}

    async def renew(self, plan_id: int, *, generation: int = 0) -> dict:
        async with self.Session() as session:
            return await renew_package(
                session, owner=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=plan_id, generation=generation,
            )


class ChangeSwitchTests(SwitchCase):
    async def test_both_ways_are_open_until_the_owner_closes_them(self) -> None:
        self.assertEqual(await self.shown(), {CURRENT: (True, False), BIG: (True, False), SMALL: (True, True)})

    async def test_off_leaves_the_renewal_and_the_next_period_only(self) -> None:
        await self.switch(CHANGE_KEY, "0")
        self.assertEqual(await self.shown(), {CURRENT: (True, False), SMALL: (False, True)})
        for attempt in (self.upgrade(), self.renew(BIG), self.renew(SMALL)):
            with self.assertRaisesRegex(ValueError, CHANGE_OFF[:20]):
                await attempt
        await self.untouched()
        self.assertFalse((await self.renew(CURRENT))["changed"])

    async def test_off_does_not_hold_back_who_buys_again_after_the_end(self) -> None:
        await self.switch(CHANGE_KEY, "0")
        await self.end_period()
        async with self.Session() as session:
            (await get_subscription(session, "rep")).access_status = "expired"
            await session.commit()
        self.assertIn(BIG, await self.shown())
        self.assertTrue((await self.renew(BIG))["changed"])

    async def test_off_makes_no_order_but_honours_a_paid_one(self) -> None:
        async def order() -> Order:
            async with self.Session() as session:
                return await create_package_order(
                    session, owner=await session.get(BotUser, self.parent.shop_id),
                    profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=BIG, generation=0,
                    difference=True,
                )

        paid = await order()
        await self.switch(CHANGE_KEY, "0")
        with self.assertRaisesRegex(ValueError, CHANGE_OFF[:20]):
            await order()
        async with self.Session() as session:
            row = await session.get(Order, paid.id)
            row.status = "paid"
            await session.commit()
            await apply_package_order(session, row)
        self.assertEqual(await self.plan_of_shop(), BIG)


class NextSwitchTests(SwitchCase):
    async def test_off_takes_no_new_choice(self) -> None:
        await self.switch(NEXT_KEY, "0")
        self.assertEqual((await self.shown())[SMALL], (True, False))
        with self.assertRaisesRegex(ValueError, NEXT_OFF[:20]):
            await self.choose()

    async def test_off_keeps_a_choice_made_before_and_lets_it_be_taken_back(self) -> None:
        kept = await self.choose()
        await self.switch(NEXT_KEY, "0")
        await self.switch(CHANGE_KEY, "0")
        self.assertIn(SMALL, await self.shown(), "the price of the waiting plan is still counted with today's extras")
        await self.end_period()
        self.assertEqual((await self.tick())["started"], 1)
        self.assertEqual((await self.change(kept)).status, DONE)

    async def test_off_still_lets_a_choice_be_cancelled(self) -> None:
        change_id = await self.choose()
        await self.switch(NEXT_KEY, "0")
        async with self.Session() as session:
            await cancel_scheduled(
                session, profile=await session.get(ResellerProfile, self.parent.profile_id), change_id=change_id,
            )


class EndWarningTests(SwitchCase):
    async def warned(self, days_left: float) -> int:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            sub.expires_at, sub.warn_sent_at = datetime.now(timezone.utc) + timedelta(days=days_left), None
            await session.commit()
        with patch("app.services.subscription_notices.notify_subscription_ending", AsyncMock()) as told:
            async with self.Session() as session:
                await run_subscription_expiry_tick(session)
        return told.await_count

    async def test_the_owner_sets_how_early_it_is_sent(self) -> None:
        for value, days_left, expected in (("3", 2.5, 1), ("3", 5, 0), ("7", 5, 1), ("1", 2.5, 0), ("0", 0.5, 0), ("junk", 2.5, 1)):
            with self.subTest(value=value, days_left=days_left):
                await self.switch(END_WARN_KEY, value)
                self.assertEqual(await self.warned(days_left), expected)

    async def test_it_is_sent_once(self) -> None:
        self.assertEqual(await self.warned(2), 1)
        with patch("app.services.subscription_notices.notify_subscription_ending", AsyncMock()) as told:
            async with self.Session() as session:
                await run_subscription_expiry_tick(session)
        told.assert_not_awaited()
