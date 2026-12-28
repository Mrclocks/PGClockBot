"""A sub-representative stops with its parent, and only what its parent stopped comes back."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import AccountHold, OrgPrincipal, ResellerProfile, VolumeHold
from app.services.account_holds import HoldRequest, open_shop_hold, start_release
from app.services.account_hold_runner import run_unfinished_holds
from app.services.pg_admin_subscription import get_subscription
from app.services.provision_gate import ProvisionError, hold_create_volume, hold_user_change
from app.services.representative_cascade import CASCADE_ACTOR, settle_children
from app.services.volume_allocation import CUSTOMER_UNAVAILABLE_MSG
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import add_member

GB = 1024**3


class UsersPanel(FakeFamilyPanel):
    """The family panel plus one user per admin."""

    def __init__(self) -> None:
        super().__init__()
        self.user_status = {1: "active", 2: "active", 3: "disabled"}
        self.owners = {1: "rep", 2: "sub", 3: "sub"}

    async def get_users(self, *, admin: str, limit: int, offset: int) -> dict:
        return {"users": [{"id": uid} for uid, owner in self.owners.items() if owner == admin][offset:offset + limit]}

    async def get_user_by_id(self, uid: int) -> dict:
        return {"id": uid, "status": self.user_status[uid], "data_limit": 10 * GB, "used_traffic": 0}

    async def set_disabled_by_id(self, uid: int, disabled: bool) -> None:
        self.user_status[uid] = "disabled" if disabled else "active"


class CascadeCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = UsersPanel()
        self.panel.add("rep", gb=150)
        self.panel.add("sub", gb=50)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=50)
            await session.commit()
        self.notify = AsyncMock()
        for target in (
            patch("app.services.pasarguard.get_pg", return_value=self.panel),
            patch("app.services.representative_cascade.notify_hold", self.notify),
            patch("app.services.account_hold_runner.notify_hold", AsyncMock()),
            patch("app.services.representative_cascade.sync_shop_bots", AsyncMock()),
            patch("app.services.account_hold_runner.sync_shop_bots", AsyncMock()),
        ):
            target.start()
            self.addCleanup(target.stop)

    async def parent_ended(self, ago: timedelta | None) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            now = datetime.now(timezone.utc)
            sub.expires_at = now - ago if ago is not None else now + timedelta(days=30)
            sub.access_status = "expired" if ago is not None else "active"
            await session.commit()

    async def tick(self) -> list[int]:
        changed = await settle_children(self.Session)
        await run_unfinished_holds(self.Session, self.panel)
        return changed

    async def child_active(self) -> bool:
        async with self.Session() as session:
            return bool(await session.scalar(select(ResellerProfile.is_active).where(ResellerProfile.id == self.child.profile_id)))

    async def sell(self, *, audience: str = "admin") -> None:
        async with self.Session() as session:
            await hold_create_volume(session, shop_id=self.child.shop_id, data_limit=GB, key="k", audience=audience)


class CutTests(CascadeCase):
    async def test_customers_stay_connected_during_the_grace_period(self) -> None:
        await self.parent_ended(timedelta(days=2))
        self.assertEqual(await self.tick(), [])
        self.assertEqual(self.panel.user_status[2], "active")
        with self.assertRaises(ProvisionError):
            await self.sell()

    async def test_after_the_grace_period_everything_stops_and_returns_with_the_parent(self) -> None:
        await self.parent_ended(timedelta(days=4))
        self.assertEqual(await self.tick(), [self.child.shop_id])
        self.assertEqual(await self.tick(), [])
        self.assertEqual((self.panel.user_status[2], self.panel.admins["sub"]["status"]), ("disabled", "disabled"))
        self.assertFalse(await self.child_active())
        self.assertEqual(self.notify.await_count, 1)
        await self.parent_ended(None)
        self.assertEqual(await self.tick(), [self.child.shop_id])
        self.assertEqual(self.panel.user_status, {1: "active", 2: "active", 3: "disabled"})
        self.assertEqual(self.panel.admins["sub"]["status"], "active")
        self.assertTrue(await self.child_active())
        await self.sell()

    async def test_a_child_turned_off_separately_stays_off_when_the_parent_returns(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            hold = await open_shop_hold(session, profile=profile, request=HoldRequest(actor="owner", reason="test"))
            hold_id = int(hold.id)
            await session.commit()
        await self.parent_ended(timedelta(days=4))
        await self.tick()
        await self.parent_ended(None)
        self.assertEqual(await self.tick(), [])
        self.assertFalse(await self.child_active())
        # Released while the parent is stopped again: the cascade takes over.
        await self.parent_ended(timedelta(days=4))
        async with self.Session() as session:
            await start_release(session, await session.get(AccountHold, hold_id))
        await run_unfinished_holds(self.Session, self.panel)
        self.assertEqual(await self.tick(), [self.child.shop_id])
        self.assertEqual(self.panel.user_status[2], "disabled")

    async def test_a_payg_suspension_of_the_parent_cuts_at_once(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            profile.billing_mode, profile.billing_suspended_at = "payg", datetime.now(timezone.utc)
            await session.commit()
        self.assertEqual(await self.tick(), [self.child.shop_id])
        async with self.Session() as session:
            hold = await session.scalar(select(AccountHold))
        self.assertEqual((hold.actor, hold.status), (CASCADE_ACTOR, "held"))

    async def test_an_unrelated_family_is_untouched(self) -> None:
        async with self.Session() as session:
            other = await add_member(session, "rep_two", gb=10)
            await add_member(session, "sub_two", parent_id=other.principal_id, gb=5)
            await session.commit()
        await self.parent_ended(timedelta(days=4))
        self.assertEqual(await self.tick(), [self.child.shop_id])


class SaleGateTests(CascadeCase):
    async def _set(self, **values: object) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            for name, value in values.items():
                setattr(profile, name, value)
            await session.commit()

    async def _drop_share(self) -> None:
        async with self.Session() as session:
            await session.delete(await get_subscription(session, "sub"))
            await session.commit()

    async def test_a_child_without_a_share_sells_nothing_even_with_oversell(self) -> None:
        await self._drop_share()
        for oversell in (False, True):
            await self._set(allow_volume_oversell=oversell)
            for limit in (GB, 0, None):
                with self.subTest(oversell=oversell, limit=limit), self.assertRaises(ProvisionError):
                    async with self.Session() as session:
                        await hold_create_volume(session, shop_id=self.child.shop_id, data_limit=limit, key="k")

    async def test_the_customer_sees_a_plain_message(self) -> None:
        await self._drop_share()
        with self.assertRaises(ProvisionError) as caught:
            await self.sell(audience="customer")
        self.assertEqual(caught.exception.message, CUSTOMER_UNAVAILABLE_MSG)

    async def test_a_change_that_adds_no_volume_still_passes(self) -> None:
        await self._drop_share()
        async with self.Session() as session:
            await hold_user_change(session, self.panel, 2, shop_id=self.child.shop_id, new_limit=5 * GB, key="k")
            self.assertIsNone(await session.scalar(select(VolumeHold.id)))
            with self.assertRaises(ProvisionError):
                await hold_user_change(session, self.panel, 2, shop_id=self.child.shop_id, new_limit=11 * GB, key="k")

    async def test_a_child_billed_per_use_keeps_selling(self) -> None:
        await self._drop_share()
        await self._set(billing_mode="payg")
        await self.sell()

    async def test_a_disabled_child_or_parent_stops_new_sales(self) -> None:
        for principal_id in (self.child.principal_id, self.parent.principal_id):
            async with self.Session() as session:
                (await session.get(OrgPrincipal, principal_id)).status = "disabled"
                await session.commit()
            with self.assertRaises(ProvisionError):
                await self.sell()
            async with self.Session() as session:
                (await session.get(OrgPrincipal, principal_id)).status = "active"
                await session.commit()
        await self.sell()

    async def test_a_level_one_shop_is_not_affected(self) -> None:
        async with self.Session() as session:
            await session.delete(await get_subscription(session, "rep"))
            await session.commit()
            await hold_create_volume(session, shop_id=self.parent.shop_id, data_limit=0, key="k")
