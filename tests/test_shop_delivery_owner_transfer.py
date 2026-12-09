"""A shop delivery through a panel client that is not logged in as the shop's own admin.

The new panel user must end up owned by the shop's admin; when that cannot be done, the delivery
is cancelled and the user it created is removed, so no customer gets a user outside the shop's limits.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from sqlalchemy import update

from app.db.models import Order, ResellerProfile
from app.services.orders import deliver_order
from tests.test_paid_order_undelivered import SHOP, UndeliveredPaidOrderTestCase

PANEL_USER = {"id": 9, "username": "u9", "subscription_url": "https://x/sub/t", "status": "active",
              "data_limit": 0, "expire": None, "used_traffic": 0}


class ShopDeliveryOwnerTransferTests(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg._login_username = None
        self.pg.create_user_from_template = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.set_owner_by_id = AsyncMock()
        self.session.add(Order(id=60, user_id=1, plan_id=1, amount=10, status="paid", reseller_id=SHOP))
        await self.session.commit()

    async def test_the_new_user_is_handed_to_the_shops_admin(self) -> None:
        delivered = await deliver_order(self.session, await self.session.get(Order, 60))
        self.assertEqual(delivered.status, "delivered")
        self.pg.set_owner_by_id.assert_awaited_once_with(9, "shopadmin")
        self.pg.delete_user_by_id.assert_not_awaited()

    async def test_without_a_shop_admin_the_delivery_is_cancelled_and_the_user_removed(self) -> None:
        await self.session.execute(update(ResellerProfile).where(ResellerProfile.user_id == SHOP)
                                   .values(pg_admin_username=None))
        await self.session.commit()
        with self.assertRaises(ValueError):
            await deliver_order(self.session, await self.session.get(Order, 60))
        self.pg.set_owner_by_id.assert_not_awaited()
        self.pg.delete_user_by_id.assert_awaited()
        self.assertNotEqual((await self.fresh(Order, 60)).status, "delivered")
