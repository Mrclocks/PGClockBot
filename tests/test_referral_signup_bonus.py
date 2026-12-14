"""The invite bonus can be paid when the friend joins, without waiting for a purchase."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, Order, OrderStatus, WalletTransaction
from app.services import orders
from app.services.referral_bonus import pay_referral_bonus
from app.services.users import clear_settings_cache, get_or_create_user, set_setting
from app.services.wallet import get_wallet_balance
from tests.postgres_support import add_shop_users, scoped_async_engine

SHOP = 41
OTHER_SHOP = 42
BONUS = 5_000


class SignupReferralBonusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        self.session = self.Session()
        clear_settings_cache()
        settings = SimpleNamespace(admin_ids=[], bot_token="main-token")
        self.config_patch = patch("app.services.users.get_settings", return_value=settings)
        self.config_patch.start()

    async def asyncTearDown(self) -> None:
        self.config_patch.stop()
        clear_settings_cache()
        await self.session.close()
        await self.engine.dispose()

    async def referrer(self, *, telegram_id: int = 100, code: str = "REF100", shop: int | None = None) -> BotUser:
        user = BotUser(telegram_id=telegram_id, referral_code=code, reseller_id=shop)
        self.session.add(user)
        await self.session.commit()
        return user

    async def configure(self, *, scope: int, bonus: int = BONUS, on_signup: str = "1") -> None:
        await set_setting(self.session, "referral_bonus", str(bonus), reseller_id=scope)
        await set_setting(self.session, "referral_bonus_on_signup", on_signup, reseller_id=scope)

    async def bonus_rows(self, referrer_id: int) -> int:
        return await self.session.scalar(
            select(func.count()).select_from(WalletTransaction).where(WalletTransaction.user_id == referrer_id)
        )

    async def test_signup_pays_the_referrer_when_the_option_is_on(self) -> None:
        referrer = await self.referrer()
        await self.configure(scope=0)
        await get_or_create_user(self.session, 200, referred_by_code="REF100")
        self.assertEqual(await get_wallet_balance(self.session, referrer.id), BONUS)

    async def test_signup_pays_nothing_while_the_option_is_off(self) -> None:
        referrer = await self.referrer()
        await self.configure(scope=0, on_signup="0")
        await get_or_create_user(self.session, 200, referred_by_code="REF100")
        self.assertEqual(await self.bonus_rows(referrer.id), 0)

    async def test_signup_without_a_referrer_pays_nobody(self) -> None:
        referrer = await self.referrer()
        await self.configure(scope=0)
        await get_or_create_user(self.session, 200)
        self.assertEqual(await self.bonus_rows(referrer.id), 0)

    async def test_first_purchase_after_a_paid_signup_does_not_pay_again(self) -> None:
        referrer = await self.referrer()
        await self.configure(scope=0)
        friend = await get_or_create_user(self.session, 200, referred_by_code="REF100")
        await get_or_create_user(self.session, 200, referred_by_code="REF100")
        order = Order(user_id=friend.id, amount=50_000, status=OrderStatus.DELIVERED.value)
        self.session.add(order)
        await self.session.commit()
        await orders._maybe_pay_referral_bonus(self.session, order)
        self.assertEqual(await self.bonus_rows(referrer.id), 1)
        self.assertEqual(await get_wallet_balance(self.session, referrer.id), BONUS)

    async def test_shop_signup_bonus_lands_in_the_shop_purse_only(self) -> None:
        referrer = await self.referrer(shop=SHOP)
        await self.configure(scope=SHOP)
        await get_or_create_user(self.session, 200, referred_by_code="REF100", reseller_owner_id=SHOP)
        self.assertEqual(await get_wallet_balance(self.session, referrer.id, shop_id=SHOP), BONUS)
        self.assertEqual(await get_wallet_balance(self.session, referrer.id), 0)
        self.assertEqual(await get_wallet_balance(self.session, referrer.id, shop_id=OTHER_SHOP), 0)

    async def test_another_shops_option_does_not_pay_in_this_shop(self) -> None:
        referrer = await self.referrer(shop=SHOP)
        await self.configure(scope=0)
        await self.configure(scope=OTHER_SHOP)
        await self.configure(scope=SHOP, on_signup="0")
        await get_or_create_user(self.session, 200, referred_by_code="REF100", reseller_owner_id=SHOP)
        self.assertEqual(await self.bonus_rows(referrer.id), 0)

    async def test_concurrent_payments_for_one_friend_credit_once(self) -> None:
        referrer = await self.referrer()
        await self.configure(scope=0)
        friend = BotUser(telegram_id=200, referral_code="FRIEND200", referred_by_id=referrer.id)
        self.session.add(friend)
        await self.session.commit()

        async def pay() -> None:
            async with self.Session() as session:
                await pay_referral_bonus(session, referred=await session.get(BotUser, friend.id), shop_id=None)

        referrer_id = referrer.id
        await asyncio.gather(pay(), pay())
        self.session.expire_all()  # the payments ran on other sessions
        self.assertEqual(await self.bonus_rows(referrer_id), 1)
        self.assertEqual(await get_wallet_balance(self.session, referrer_id), BONUS)


if __name__ == "__main__":
    unittest.main()
