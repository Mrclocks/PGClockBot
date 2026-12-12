"""A wholesale order whose panel fails half way: no service row is left behind and nothing is half delivered."""

from __future__ import annotations

from unittest.mock import AsyncMock

from sqlalchemy import func, select

from app.db.models import Order, UserService
from app.services.orders import deliver_order
from tests.test_paid_order_undelivered import PanelDown, UndeliveredPaidOrderTestCase

QUANTITY = 3


def panel_user(user_id: int) -> dict[str, object]:
    return {"id": user_id, "username": f"u{user_id}", "subscription_url": f"https://x/sub/{user_id}"}


class WholesaleRollbackTests(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.session.add(Order(id=60, user_id=1, plan_id=1, amount=30, status="paid",
                               quantity=QUANTITY, note=f"wholesale:{QUANTITY}"))
        await self.session.commit()

    async def deliver(self) -> Order:
        return await deliver_order(self.session, await self.session.get(Order, 60))

    async def service_count(self) -> int:
        self.session.expire_all()
        return int(await self.session.scalar(select(func.count()).select_from(UserService)))

    async def test_every_service_is_created_when_the_panel_answers(self) -> None:
        self.pg.create_user_from_template = AsyncMock(side_effect=[panel_user(i) for i in (21, 22, 23)])
        delivered = await self.deliver()
        self.assertEqual(delivered.status, "delivered")
        self.assertEqual(await self.service_count(), QUANTITY)

    async def test_a_failure_part_way_removes_the_created_users_and_their_rows(self) -> None:
        self.pg.create_user_from_template = AsyncMock(
            side_effect=[panel_user(21), panel_user(22), PanelDown("panel timeout")])
        with self.assertRaises(PanelDown):
            await self.deliver()
        self.assertEqual(sorted(call.args[0] for call in self.pg.delete_user_by_id.await_args_list), [21, 22])
        self.assertEqual(await self.service_count(), 0)
        order = await self.session.get(Order, 60)
        self.assertEqual((order.status, order.service_id), ("paid", None))

    async def test_a_retry_after_the_rollback_delivers_the_full_quantity(self) -> None:
        self.pg.create_user_from_template = AsyncMock(
            side_effect=[panel_user(21), PanelDown("panel timeout"), *(panel_user(i) for i in (31, 32, 33))])
        with self.assertRaises(PanelDown):
            await self.deliver()
        delivered = await self.deliver()
        self.assertEqual(delivered.status, "delivered")
        self.session.expire_all()
        names = sorted(await self.session.scalars(select(UserService.pg_username)))
        self.assertEqual(names, ["u31", "u32", "u33"])
