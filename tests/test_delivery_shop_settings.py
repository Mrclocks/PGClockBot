"""A shop order's delivery message uses that shop's settings, not the platform's, and renders them safely."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, ResellerSetting, Setting, UserService
from app.services.delivery import build_delivery_content, send_delivery_to_user
from app.services.users import clear_settings_cache
from tests.postgres_support import scoped_async_engine

SHOP_OWNER_ID = 900
CUSTOMER_ID = 7
SHOP_TITLE = "سرویس فروشگاه آماده شد"
PLATFORM_TITLE = "سرویس پلتفرم آماده شد"
# An admin-edited text that tries to reach Python internals through a placeholder.
SUCCESS_TEXT = "سفارش {order_id} {order_id.__class__.__mro__}"


class DeliveryShopSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        clear_settings_cache()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all(
            [
                BotUser(id=SHOP_OWNER_ID, telegram_id=9000, referral_code="shop", role="reseller"),
                BotUser(id=CUSTOMER_ID, telegram_id=7000, referral_code="cust", role="user"),
            ]
        )
        await self.session.flush()
        self.session.add_all(
            [
                Setting(key="delivery_title", value=PLATFORM_TITLE),
                ResellerSetting(reseller_user_id=SHOP_OWNER_ID, key="delivery_title", value=SHOP_TITLE),
                ResellerSetting(reseller_user_id=SHOP_OWNER_ID, key="qr_enabled", value="0"),
                ResellerSetting(reseller_user_id=SHOP_OWNER_ID, key="purchase_success_text", value=SUCCESS_TEXT),
                UserService(id=5, bot_user_id=CUSTOMER_ID, pg_username="u5", subscription_url="https://sub.test/u5"),
            ]
        )
        await self.session.flush()
        self.order = Order(
            id=3, user_id=CUSTOMER_ID, reseller_id=SHOP_OWNER_ID, amount=10, status="delivered", service_id=5
        )
        self.session.add(self.order)
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()
        clear_settings_cache()

    async def test_the_delivery_content_takes_the_shop_title(self) -> None:
        content = await build_delivery_content(self.session, None, self.order)
        self.assertIn(SHOP_TITLE, content["text"])
        self.assertNotIn(PLATFORM_TITLE, content["text"])

    async def test_the_sent_delivery_message_takes_the_shop_title(self) -> None:
        bot = MagicMock()
        bot.send_message = AsyncMock()
        bot.send_photo = AsyncMock()
        await send_delivery_to_user(bot, 7000, self.session, None, self.order)
        sent = " ".join(str(call.args[1]) for call in bot.send_message.await_args_list if len(call.args) > 1)
        sent += " ".join(str(call.kwargs.get("text", "")) for call in bot.send_message.await_args_list)
        self.assertIn(SHOP_TITLE, sent)
        self.assertNotIn(PLATFORM_TITLE, sent)

    async def test_a_placeholder_cannot_reach_python_internals(self) -> None:
        content = await build_delivery_content(self.session, None, self.order)
        self.assertIn("سفارش 3", content["text"])
        self.assertNotIn("<class", content["text"])
        self.assertNotIn("&lt;class", content["text"])


if __name__ == "__main__":
    unittest.main()
