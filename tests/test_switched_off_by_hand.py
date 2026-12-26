"""What staff turned off in the panel is not sold to and never comes back on by a payment."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.db.models import Order, ServiceAddonPack
from app.services.orders import pay_with_wallet
from app.services.reseller_package import package_overview
from app.services.service_addons import assert_pack_sale_open, create_addon_order, preview_addon
from app.services.service_renewals import preview_renewal
from app.services.switched_off import ADMIN_OFF, SERVICE_OFF
from tests import test_service_automation as automation
from tests.test_renewal_preview import GB, RenewalFixture
from tests.test_reseller_package import BRONZE, ResellerPackageTestCase
from tests.test_service_emergency import ON, EmergencyCase, EmergencyError
from tests.test_service_reservations import ReservationTestCase


class CustomerServiceOffTests(RenewalFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pack = ServiceAddonPack(id=5, name="5 GB", kind="volume", amount=5, price=100)
        self.session.add(self.pack)
        await self.session.commit()

    async def wallet(self) -> int:
        await self.session.refresh(self.user)
        return int(self.user.wallet_balance)

    async def test_no_renewal_or_pack_is_offered(self) -> None:
        self.pg.info["status"] = "disabled"
        for sale in (
            preview_renewal(self.session, user_id=1, service=self.service, plan=self.plan),
            preview_addon(self.session, user_id=1, service=self.service, pack=self.pack),
            assert_pack_sale_open(self.session, self.service, shop_id=None),
        ):
            with self.assertRaisesRegex(ValueError, SERVICE_OFF):
                await sale
        self.assertEqual(await self.session.scalar(select(func.count(Order.id))), 0)
        self.assertEqual((await self.wallet(), self.pg.writes), (1000, []))

    async def test_a_silent_panel_does_not_stop_the_sale_of_a_pack(self) -> None:
        with patch.object(self.pg, "get_user_by_id", AsyncMock(side_effect=TimeoutError())):
            await assert_pack_sale_open(self.session, self.service, shop_id=None)

    async def test_turned_off_after_the_order_gets_the_period_and_stays_off(self) -> None:
        order = await self.create()
        self.pg.info["status"] = "disabled"
        await pay_with_wallet(self.session, order, self.user)
        self.assertEqual((order.status, self.pg.info["status"]), ("delivered", "disabled"))
        self.assertEqual((self.pg.info["data_limit"], await self.wallet()), (20 * GB, 800))

    async def test_turned_off_after_the_order_gets_the_pack_and_stays_off(self) -> None:
        order = await create_addon_order(self.session, user_id=1, service=self.service, pack=self.pack)
        self.pg.info["status"] = "disabled"
        await pay_with_wallet(self.session, order, self.user)
        self.assertEqual((order.status, self.pg.info["status"]), ("delivered", "disabled"))
        self.assertEqual(self.pg.info["data_limit"], 15 * GB)


class AutomationOffTests(unittest.IsolatedAsyncioTestCase):
    # Reuses the automation fixture without re-running its tests.
    asyncSetUp = automation.AutomationTests.asyncSetUp
    asyncTearDown = automation.AutomationTests.asyncTearDown
    enable, tick, snapshot = automation.AutomationTests.enable, automation.AutomationTests.tick, automation.AutomationTests.snapshot

    async def test_automatic_renewal_takes_nothing(self) -> None:
        await self.enable()
        self.pg.info["status"] = "disabled"
        await self.tick()
        user, _row, orders, ledger = await self.snapshot()
        self.assertEqual((user.wallet_balance, orders, ledger), (1000, [], []))


class ReservationOffTests(ReservationTestCase):
    async def test_a_reserved_plan_waits_until_the_service_is_on_again(self) -> None:
        row = await self.reserve()
        self.pg.run_out()
        status = self.pg.info["status"]
        self.pg.info["status"] = "disabled"
        await self.tick(row.id)
        _user, rows, orders, *_ = await self.state()
        self.assertEqual((rows[0].status, orders, self.pg.writes), ("reserved", [], []))
        self.pg.info["status"] = status
        await self.tick(row.id)
        self.assertEqual((await self.state())[1][0].status, "done")


class EmergencyOffTests(EmergencyCase):
    async def test_no_emergency_volume_is_asked_for(self) -> None:
        self.panel.info["status"] = "disabled"
        with self.assertRaisesRegex(EmergencyError, SERVICE_OFF):
            await self.ask(ON)
        self.assertEqual(await self.rows(), [])


class RepresentativeOffTests(ResellerPackageTestCase):
    async def turn_off(self) -> None:
        admin = dict(await self.pg.get_admin("shop1"), status="disabled")
        self.pg.get_admin = AsyncMock(return_value=admin)

    async def test_a_representative_cannot_pay_to_come_back_on(self) -> None:
        await self.turn_off()
        overview = await package_overview(self.session, await self.profile())
        self.assertEqual({c.plan.id: c.blocked for c in overview.choices}[BRONZE], ADMIN_OFF)
        with self.assertRaisesRegex(ValueError, ADMIN_OFF):
            await self.renew(BRONZE)
        self.assertEqual(await self.wallet(), 1_000_000)

    async def test_an_ended_subscription_is_still_renewed_by_paying(self) -> None:
        await self.turn_off()
        overview = await package_overview(self.session, await self.profile())
        overview.sub.access_status, overview.sub.expires_at = "expired", datetime(2026, 1, 1, tzinfo=timezone.utc)
        await self.session.commit()
        self.assertNotIn(ADMIN_OFF, {c.blocked for c in (await package_overview(self.session, await self.profile())).choices})
