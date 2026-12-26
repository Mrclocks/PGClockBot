"""A sale the panel would refuse is stopped before the buyer pays, in words that say nothing about the shop."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import func, select, update

from app.db.models import BotUser, Order, Payment, ServiceAddonPack, UserService
from app.services import orders, pg_link_watchdog
from app.services.orders import PANEL_SILENT_FOR_CUSTOMER, create_order, pay_with_wallet, start_method_payment
from app.services.pasarguard import PasarGuardError
from app.services.pg_quota import PgQuotaError, PgQuotaUnreadable, assert_can_create_user
from app.services.provision_gate import ProvisionBoundError, ProvisionError, ProvisionUnreadable
from app.services.volume_allocation import CUSTOMER_UNAVAILABLE_MSG, VolumeAllocationError
from tests.test_paid_order_undelivered import SHOP, UndeliveredPaidOrderTestCase

ADMIN_REFUSAL = "ادمین «shopadmin» در پاسارگارد یافت نشد"
GB = 1024**3


class SaleTestCase(UndeliveredPaidOrderTestCase):
    shop_id = SHOP

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.create_gate = AsyncMock()
        self.change_gate = AsyncMock()
        self.silent = AsyncMock(return_value=False)
        for target, fake in (
            ("app.services.orders.assert_provision_create", self.create_gate),
            ("app.services.orders.assert_provision_renew", self.change_gate),
            ("app.services.orders.panel_is_silent", self.silent),
        ):
            patcher = patch(target, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def count(self, model: type) -> int:
        return int(await self.session.scalar(select(func.count(model.id))) or 0)

    async def pending_order(self, **values: object) -> Order:
        order = Order(id=70, user_id=1, amount=10, status="pending", reseller_id=SHOP, **{"plan_id": 1, **values})
        self.session.add(order)
        await self.session.commit()
        return order

    async def shop_service(self) -> UserService:
        service = UserService(id=5, bot_user_id=1, plan_id=1, pg_user_id=9, pg_username="u9", shop_id=SHOP)
        self.session.add(service)
        await self.session.commit()
        return service


class OrderCreationTests(SaleTestCase):
    async def test_a_full_shop_takes_no_order_and_its_account_is_not_named(self) -> None:
        self.create_gate.side_effect = ProvisionError(ADMIN_REFUSAL)
        with self.assertRaises(ValueError) as refused:
            await create_order(self.session, user_id=1, plan_id=1)
        self.assertEqual(str(refused.exception), CUSTOMER_UNAVAILABLE_MSG)
        self.assertEqual(await self.count(Order), 0)

    async def test_a_silent_panel_does_not_stop_the_sale(self) -> None:
        self.create_gate.side_effect = ProvisionUnreadable("پاسخ نداد")
        self.assertEqual((await create_order(self.session, user_id=1, plan_id=1)).status, "pending")

    async def test_only_a_size_the_buyer_chose_is_explained(self) -> None:
        self.create_gate.side_effect = ProvisionBoundError("حداکثر 5 گیگابایت")
        with self.assertRaisesRegex(ValueError, CUSTOMER_UNAVAILABLE_MSG):
            await create_order(self.session, user_id=1, plan_id=1)
        with self.assertRaisesRegex(ValueError, "حداکثر 5"):
            await orders.create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)

    async def test_a_custom_order_of_a_blocked_shop_does_not_name_its_account(self) -> None:
        self.create_gate.side_effect = ProvisionError(ADMIN_REFUSAL)
        with self.assertRaises(ValueError) as refused:
            await orders.create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)
        self.assertEqual(str(refused.exception), CUSTOMER_UNAVAILABLE_MSG)


class PaymentStartTests(SaleTestCase):
    async def test_a_shop_that_filled_up_after_the_order_shows_no_card(self) -> None:
        order = await self.pending_order()
        self.create_gate.side_effect = ProvisionError(ADMIN_REFUSAL)
        with self.assertRaisesRegex(ValueError, CUSTOMER_UNAVAILABLE_MSG):
            await start_method_payment(self.session, order, 1, "card")
        self.assertEqual((await self.count(Payment), (await self.fresh(Order, 70)).status), (0, "pending"))

    async def test_a_renewal_and_a_pack_ask_whether_the_shop_may_change_users(self) -> None:
        await self.shop_service()
        self.change_gate.side_effect = ProvisionError(ADMIN_REFUSAL)
        for note in ("renew:5", "svc_addon:1:5:volume:10"):
            with self.subTest(note=note):
                order = await self.pending_order(note=note, service_id=5)
                with self.assertRaisesRegex(ValueError, CUSTOMER_UNAVAILABLE_MSG):
                    await start_method_payment(self.session, order, 1, "card")
                await self.session.delete(order)
                await self.session.commit()
        self.create_gate.assert_not_awaited()

    async def test_a_renewal_beyond_the_shops_volume_shows_no_card(self) -> None:
        await self.shop_service()
        terms = {"version": 1, "volume_bytes": 50 * GB, "duration_seconds": 86400}
        order = await self.pending_order(note="renew:5", service_id=5, renewal_snapshot=json.dumps(terms))
        self.pg.get_user_by_id = AsyncMock(return_value={
            "id": 9, "username": "u9", "status": "active", "data_limit": 10 * GB, "used_traffic": 10 * GB, "expire": None,
        })
        ceiling = AsyncMock(side_effect=VolumeAllocationError("full", for_customer=True))
        with patch("app.services.orders.shop_is_gated", AsyncMock(return_value=True)), patch(
            "app.services.orders.assert_volume_delta_allowed", ceiling
        ), self.assertRaises(ValueError):
            await start_method_payment(self.session, order, 1, "card")
        self.assertEqual(ceiling.await_args.kwargs["delta_bytes"], 50 * GB)
        self.assertEqual(await self.count(Payment), 0)

    async def test_a_pack_beyond_the_shops_volume_shows_no_card(self) -> None:
        await self.shop_service()
        order = await self.pending_order(plan_id=None, note="svc_addon:1:5:volume:10", service_id=5)
        ceiling = AsyncMock(side_effect=VolumeAllocationError("full", for_customer=True))
        with patch("app.services.service_addons.assert_volume_delta_allowed", ceiling), self.assertRaises(ValueError):
            await start_method_payment(self.session, order, 1, "card")
        self.assertEqual(ceiling.await_args.kwargs["delta_bytes"], 10 * GB)
        self.assertEqual(await self.count(Payment), 0)

    async def test_a_pack_is_not_ordered_while_the_shop_is_blocked(self) -> None:
        from app.services.service_addons import create_addon_order

        service = await self.shop_service()
        self.change_gate.side_effect = ProvisionError(ADMIN_REFUSAL)
        with patch("app.services.service_addons.validate_addon_selection", AsyncMock()), self.assertRaisesRegex(
            ValueError, CUSTOMER_UNAVAILABLE_MSG
        ):
            await create_addon_order(
                self.session, user_id=1, service=service,
                pack=ServiceAddonPack(id=1, name="p", kind="volume", amount=10, price=5),
            )
        self.assertEqual(await self.count(Order), 0)


class WalletPurchaseTests(SaleTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.shop_id = None
        await self.session.execute(update(BotUser).where(BotUser.id == 1).values(wallet_balance=100))
        self.session.add(Order(id=71, user_id=1, plan_id=1, amount=40, status="pending"))
        await self.session.commit()

    async def buy(self) -> None:
        order, user = await self.session.get(Order, 71), await self.session.get(BotUser, 1)
        await self.session.refresh(user)
        await pay_with_wallet(self.session, order, user)

    async def test_a_silent_panel_refuses_before_the_debit(self) -> None:
        self.silent.return_value = True
        with self.assertRaises(ValueError) as refused:
            await self.buy()
        self.assertEqual(str(refused.exception), PANEL_SILENT_FOR_CUSTOMER)
        self.assertEqual(await self.count(Payment), 0)
        self.assertEqual((await self.fresh(BotUser, 1)).wallet_balance, 100)
        self.assertEqual((await self.fresh(Order, 71)).status, "pending")
        self.pg.create_user_from_template.assert_not_awaited()


class PanelSilenceTests(unittest.IsolatedAsyncioTestCase):
    async def _answer(self, outcome: object) -> bool:
        client = SimpleNamespace(request=AsyncMock(side_effect=[outcome]))
        with patch.object(pg_link_watchdog, "get_pg", return_value=client):
            return await pg_link_watchdog.panel_is_silent(within=1)

    async def test_only_a_missing_answer_counts_as_silence(self) -> None:
        for outcome, expected in (
            ({}, False), (PasarGuardError("no", 403), False), (PasarGuardError("bad gateway", 502), True),
            (httpx.ConnectError("x"), True), (httpx.ReadTimeout("x"), True),
        ):
            with self.subTest(outcome=repr(outcome)):
                self.assertIs(await self._answer(outcome), expected)


class QuotaReadTests(unittest.IsolatedAsyncioTestCase):
    async def _check(self, failure: Exception) -> None:
        client = SimpleNamespace(
            get_current_admin=AsyncMock(side_effect=failure), get_admin=AsyncMock(side_effect=failure),
            get_admin_by_username=AsyncMock(side_effect=failure),
        )
        staff = {"role": "reseller", "pg_admin_username": "shopadmin"}
        await assert_can_create_user(staff, client=client)

    async def test_a_silent_panel_is_not_reported_as_a_missing_admin(self) -> None:
        with self.assertRaises(PgQuotaUnreadable) as unreadable:
            await self._check(httpx.ConnectTimeout("x"))
        self.assertNotIn("shopadmin", str(unreadable.exception))

    async def test_an_answered_lookup_still_says_the_admin_is_missing(self) -> None:
        with self.assertRaisesRegex(PgQuotaError, "یافت نشد"):
            await self._check(PasarGuardError("not found", 404))


if __name__ == "__main__":
    unittest.main()
