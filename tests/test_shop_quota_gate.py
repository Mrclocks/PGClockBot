"""A shop's delivery or renewal goes through the shop's own panel client, and one its quota refuses never reaches it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.db.models import Order, Plan, UserService
from app.services.orders import apply_renewal, deliver_order
from app.services.provision_gate import ProvisionError
from tests.test_paid_order_undelivered import SHOP, UndeliveredPaidOrderTestCase

PANEL_USER = {"id": 9, "username": "u9", "subscription_url": "https://x/sub/t", "status": "active",
              "data_limit": 0, "expire": None, "used_traffic": 0}
PANEL_CALLS = ("create_user_from_template", "modify_user_by_id", "get_user_by_id", "modify_user_with_template")
QUOTA_FULL = "سقف کاربران پنل این فروشگاه پر است"


class ShopQuotaGateTests(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for name in PANEL_CALLS:
            setattr(self.pg, name, AsyncMock(return_value=dict(PANEL_USER)))
        self.refuse = AsyncMock(side_effect=ProvisionError(QUOTA_FULL))
        for target in ("app.services.orders.assert_provision_create", "app.services.orders.assert_provision_renew"):
            patcher = patch(target, self.refuse)
            patcher.start()
            self.addCleanup(patcher.stop)

    def panel_writes(self) -> int:
        return sum(getattr(self.pg, name).await_count
                   for name in ("create_user_from_template", "modify_user_by_id", "modify_user_with_template"))

    async def test_a_delivery_over_the_shops_quota_is_refused(self) -> None:
        self.session.add(Order(id=50, user_id=1, plan_id=1, amount=10, status="paid", reseller_id=SHOP))
        await self.session.commit()
        with self.assertRaises(ValueError) as refused:
            await deliver_order(self.session, await self.session.get(Order, 50))
        self.assertIn(QUOTA_FULL, str(refused.exception))
        self.assertEqual(self.panel_writes(), 0)

    async def renew_shop_service(self) -> Order:
        self.session.add(UserService(id=5, bot_user_id=1, plan_id=1, pg_user_id=9, pg_username="u9", shop_id=SHOP))
        await self.session.flush()
        self.session.add(Order(id=51, user_id=1, plan_id=1, amount=10, status="paid", note="renew:5",
                               service_id=5, reseller_id=SHOP))
        await self.session.commit()
        return await apply_renewal(self.session, await self.session.get(Order, 51),
                                   await self.session.get(UserService, 5), await self.session.get(Plan, 1))

    async def test_a_renewal_over_the_shops_quota_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            await self.renew_shop_service()
        self.assertEqual(self.panel_writes(), 0)

    async def test_a_shop_renewal_writes_through_the_shops_own_client(self) -> None:
        self.refuse.side_effect = None
        platform_panel = SimpleNamespace(**{name: AsyncMock(return_value=dict(PANEL_USER)) for name in PANEL_CALLS})
        with patch("app.services.orders.get_pg", return_value=platform_panel):
            await self.renew_shop_service()
        self.assertEqual(self.panel_writes(), 1)
        self.assertFalse(any(getattr(platform_panel, name).await_count for name in PANEL_CALLS))
