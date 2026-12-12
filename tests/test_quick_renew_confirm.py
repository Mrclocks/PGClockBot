"""«🔄 تمدید سریع» asks first, names the service it will renew, and renews only that service on confirm."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.handlers import reseller
from app.bot.quick_renew_confirm import confirmed_ids, quick_renew_confirm_text
from app.db.models import BotUser, Order, OrderStatus, Plan, UserService
from app.services.users_quick import QuickRenewTarget, quick_renew_target, quick_renew_user
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users

SHOP_ID = 5
OTHER_SHOP_ID = 6
CUSTOMER_ID = 7
PLAN_ID = 3
PLATFORM_SVC, SHOP_SVC = 11, 12


class QuickRenewTargetTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP_ID, OTHER_SHOP_ID)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER_ID, telegram_id=107, referral_code="cust", role="user", reseller_id=SHOP_ID),
                Plan(id=PLAN_ID, name="ماهانه", price=1000, duration_days=30, data_limit_gb=50),
                Order(id=101, user_id=CUSTOMER_ID, reseller_id=None, amount=1, status=OrderStatus.DELIVERED.value),
                Order(id=102, user_id=CUSTOMER_ID, reseller_id=SHOP_ID, amount=1, status=OrderStatus.DELIVERED.value),
                UserService(id=PLATFORM_SVC, bot_user_id=CUSTOMER_ID, pg_username="plat", plan_id=PLAN_ID,
                            remark="order:101", shop_id=None),
                UserService(id=SHOP_SVC, bot_user_id=CUSTOMER_ID, pg_username="shopsvc", plan_id=PLAN_ID,
                            remark="order:102", shop_id=SHOP_ID),
            ])
            await session.commit()

    async def test_target_names_the_service_and_plan_without_renewing(self) -> None:
        with patch("app.services.bot_user_admin.admin_renew_service", AsyncMock()) as renew:
            async with self.Session() as session:
                customer = await session.get(BotUser, CUSTOMER_ID)
                target = await quick_renew_target(session, customer, shop_id=None)
        renew.assert_not_awaited()
        self.assertEqual(target, QuickRenewTarget(PLATFORM_SVC, "plat", "ماهانه", 30, 50.0))

    async def test_each_shop_sees_only_its_own_service(self) -> None:
        async with self.Session() as session:
            customer = await session.get(BotUser, CUSTOMER_ID)
            target = await quick_renew_target(session, customer, shop_id=SHOP_ID)
            self.assertEqual(target.service_id, SHOP_SVC)
            with self.assertRaises(ValueError):
                await quick_renew_target(session, customer, shop_id=OTHER_SHOP_ID)

    async def test_confirm_renews_the_confirmed_service_only(self) -> None:
        with patch("app.services.bot_user_admin.admin_renew_service", AsyncMock()) as renew:
            async with self.Session() as session:
                customer = await session.get(BotUser, CUSTOMER_ID)
                svc, _label = await quick_renew_user(session, customer, service_id=SHOP_SVC, shop_id=SHOP_ID)
        self.assertEqual(svc.id, SHOP_SVC)
        renew.assert_awaited_once()

    async def test_confirm_refuses_a_service_of_another_shop(self) -> None:
        with patch("app.services.bot_user_admin.admin_renew_service", AsyncMock()) as renew:
            async with self.Session() as session:
                customer = await session.get(BotUser, CUSTOMER_ID)
                with self.assertRaises(ValueError):
                    await quick_renew_user(session, customer, service_id=PLATFORM_SVC, shop_id=SHOP_ID)
        renew.assert_not_awaited()


class ConfirmTextTests(unittest.TestCase):
    def test_names_are_escaped(self) -> None:
        text = quick_renew_confirm_text(QuickRenewTarget(1, "<b>x</b>", "<i>p</i>", 30, 50.0))
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertIn("&lt;i&gt;p&lt;/i&gt;", text)
        self.assertNotIn("<i>p</i>", text)

    def test_unlimited_plan_says_so(self) -> None:
        text = quick_renew_confirm_text(QuickRenewTarget(1, "u", "p", 0, None))
        self.assertIn("نامحدود · نامحدود", text)

    def test_confirm_callback_ids_are_parsed(self) -> None:
        self.assertEqual(confirmed_ids("res:userrenewok:7:12"), (7, 12))
        self.assertIsNone(confirmed_ids("res:userrenewok:7"))


class ShopQuickRenewHandlerTests(unittest.IsolatedAsyncioTestCase):
    def _callback(self, data: str) -> SimpleNamespace:
        return SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace())

    def _patches(self, *, renew: AsyncMock) -> list:
        customer = SimpleNamespace(id=CUSTOMER_ID)
        return [
            patch.object(reseller, "_actor", AsyncMock(return_value=(SHOP_ID, SimpleNamespace()))),
            patch.object(reseller, "has_bot_perm", return_value=True),
            patch.object(reseller, "is_shop_customer", AsyncMock(return_value=True)),
            patch.object(reseller, "quick_renew_target",
                         AsyncMock(return_value=QuickRenewTarget(SHOP_SVC, "shopsvc", "ماهانه", 30, 50.0))),
            patch.object(reseller, "quick_renew_user", renew),
            patch.object(reseller, "safe_edit_text", AsyncMock()),
            patch.object(reseller, "rollback_quiet", AsyncMock()),
        ], customer

    async def _run(self, handler, data: str, renew: AsyncMock):
        patches, customer = self._patches(renew=renew)
        session = SimpleNamespace(get=AsyncMock(return_value=customer), commit=AsyncMock())
        callback = self._callback(data)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        await handler(callback, session, SimpleNamespace())
        return callback

    async def test_first_tap_asks_and_does_not_renew(self) -> None:
        renew = AsyncMock()
        await self._run(reseller.res_user_quick_renew, f"res:userrenew:{CUSTOMER_ID}", renew)
        renew.assert_not_awaited()
        markup = reseller.safe_edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, f"res:userrenewok:{CUSTOMER_ID}:{SHOP_SVC}")

    async def test_confirm_renews_the_named_service_in_the_staff_shop(self) -> None:
        renew = AsyncMock(return_value=(SimpleNamespace(), "ماهانه"))
        await self._run(reseller.res_user_quick_renew_confirm, f"res:userrenewok:{CUSTOMER_ID}:{SHOP_SVC}", renew)
        renew.assert_awaited_once()
        self.assertEqual(renew.await_args.kwargs, {"service_id": SHOP_SVC, "shop_id": SHOP_ID})

    async def test_confirm_for_a_customer_of_another_shop_is_refused(self) -> None:
        renew = AsyncMock()
        patches, customer = self._patches(renew=renew)
        patches[2] = patch.object(reseller, "is_shop_customer", AsyncMock(return_value=False))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        session = SimpleNamespace(get=AsyncMock(return_value=customer), commit=AsyncMock())
        callback = self._callback(f"res:userrenewok:{CUSTOMER_ID}:{SHOP_SVC}")
        await reseller.res_user_quick_renew_confirm(callback, session, SimpleNamespace())
        renew.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
