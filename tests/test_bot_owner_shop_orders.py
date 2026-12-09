"""On the platform bot the Owner sees only platform orders and receipts; on a shop bot, staff reach the shop settings
only with that permission."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import update

from app.bot.handlers.reply_nav import _SoftCallback
from app.db.models import BotUser, Order, Payment, ResellerProfile
from app.services.bot_feedback_texts import NO_SHOP_SETTINGS_ACCESS
from tests.chat_sim import ChatSim
from tests.postgres_support import add_rows

OWNER_TG = 6501
SHOP = 41
PLATFORM_ORDER, SHOP_ORDER = 31, 32
PLATFORM_PAYMENT, SHOP_PAYMENT = 341, 342


class OwnerShopOrdersTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(OWNER_TG)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [
                BotUser(id=SHOP, telegram_id=9041, referral_code="s41", role="reseller"),
                BotUser(id=11, telegram_id=7011, referral_code="c11"),
                Order(id=PLATFORM_ORDER, user_id=11, amount=1_000, status="awaiting_receipt"),
                Order(id=SHOP_ORDER, user_id=11, amount=2_000, status="awaiting_receipt", reseller_id=SHOP),
                Payment(id=PLATFORM_PAYMENT, user_id=11, order_id=PLATFORM_ORDER, amount=1_000,
                        status="pending", receipt_file_id="r1"),
                Payment(id=SHOP_PAYMENT, user_id=11, order_id=SHOP_ORDER, amount=2_000,
                        status="pending", receipt_file_id="r2"),
            ])
            await session.commit()
        await self.sim.type("/start")

    def everything_shown(self) -> str:
        return " ".join(f"{shown.text} {shown.inline}" for shown in self.sim.telegram.messages.values())

    async def tap(self, data: str) -> None:
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, data)

    async def test_the_order_list_holds_only_platform_orders(self) -> None:
        await self.tap("adm:orders")
        shown = self.everything_shown()
        self.assertIn(f"adm:order:{PLATFORM_ORDER}", shown)
        self.assertNotIn(f"adm:order:{SHOP_ORDER}", shown)

    async def test_a_shop_order_cannot_be_opened(self) -> None:
        await self.tap(f"adm:order:{SHOP_ORDER}")
        self.assertIn("نماینده", self.sim.telegram.alerts[-1])

    async def test_a_shop_order_cannot_be_approved_or_rejected(self) -> None:
        for action in ("ok", "no"):
            await self.tap(f"ordrev:{action}:{SHOP_ORDER}")
            self.assertIn("نماینده", self.sim.telegram.alerts[-1])
        async with self.sim.Session() as session:
            self.assertEqual((await session.get(Order, SHOP_ORDER)).status, "awaiting_receipt")

    async def test_going_home_edits_the_panel_without_a_second_menu(self) -> None:
        await self.tap("adm:orders")
        before = len(self.sim.telegram.messages)
        await self.tap("adm:home")
        self.assertEqual(len(self.sim.telegram.messages), before)
        self.assertLessEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())

    async def test_the_receipt_queue_holds_only_platform_receipts(self) -> None:
        await self.tap("adm:payments")
        shown = self.everything_shown()
        self.assertIn(f"#{PLATFORM_PAYMENT}", shown)
        self.assertNotIn(f"#{SHOP_PAYMENT}", shown)


class ShopBotCase(unittest.IsolatedAsyncioTestCase):
    """The shop's owner in a chat with the shop's own bot."""

    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6502, name="Shop owner")
        await self.sim.start_shop(staff=True)
        self.addAsyncCleanup(self.sim.stop)

    async def open_settings(self, permissions: str | None, *, bot_permissions: str | None = None) -> str:
        async with self.sim.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == 90)
                                  .values(web_permissions=permissions, bot_permissions=bot_permissions))
            await session.commit()
        await self.sim.type("/start")
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, "nv:res:ra:res_settings")
        return " ".join(shown.text for shown in self.sim.telegram.visible() if shown.from_bot)



class ShopSettingsPermissionTests(ShopBotCase):
    """A shop's staff open the shop settings only with the «تنظیمات فروشگاه» permission."""

    async def test_without_the_permission_the_settings_are_refused(self) -> None:
        self.assertIn(NO_SHOP_SETTINGS_ACCESS, await self.open_settings('["orders"]'))

    async def test_with_the_permission_the_settings_open(self) -> None:
        self.assertNotIn(NO_SHOP_SETTINGS_ACCESS, await self.open_settings('["orders","shop_settings"]'))

    async def test_the_bot_follows_the_web_permissions_not_the_mirrored_column(self) -> None:
        shown = await self.open_settings('["orders"]', bot_permissions='["orders","shop_settings"]')
        self.assertIn(NO_SHOP_SETTINGS_ACCESS, shown)


class ReplyMenuDenialTests(unittest.IsolatedAsyncioTestCase):
    """A reply-menu action refused inside an inline handler shows the refusal on the «⏳» bubble, with a way back."""

    async def test_a_refusal_replaces_the_waiting_bubble(self) -> None:
        bubble = MagicMock(from_user=None, bot=None, edit_text=AsyncMock())
        await _SoftCallback(bubble, "res:orders", back_callback="nv:res:hub").answer("دسترسی ندارید", show_alert=True)
        text, markup = bubble.edit_text.await_args.args[0], bubble.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(text, "دسترسی ندارید")
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "nv:res:hub")

    async def test_a_silent_acknowledgement_leaves_the_bubble_alone(self) -> None:
        bubble = MagicMock(from_user=None, bot=None, edit_text=AsyncMock())
        await _SoftCallback(bubble, "res:orders").answer()
        bubble.edit_text.assert_not_awaited()


class ShopBotPanelHubTests(ShopBotCase):
    """A shop's own bot never opens the PasarGuard hub or offers panel nodes."""

    async def test_the_panel_hub_is_refused_on_a_shop_bot(self) -> None:
        await self.sim.type("/start")
        before = len(self.sim.telegram.messages)
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, "nv:adm:pg")
        new = [shown for key, shown in self.sim.telegram.messages.items() if key > before and shown.from_bot]
        callbacks = [data for shown in self.sim.telegram.visible() for row in shown.inline for _, data in row]
        self.assertFalse([data for data in callbacks if data.startswith(("apg", "pg:", "nv:pg"))], callbacks)
        self.assertTrue(new or self.sim.telegram.alerts, self.sim.screen())

    async def test_the_shop_settings_offer_no_panel_nodes(self) -> None:
        shown = await self.open_settings('["orders","shop_settings"]')
        labels = [label for item in self.sim.telegram.visible() for row in item.inline for label, _ in row]
        self.assertNotIn("نود", shown + " ".join(labels))
