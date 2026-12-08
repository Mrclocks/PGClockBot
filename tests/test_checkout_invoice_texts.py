"""The purchase invoice: title and row labels are editable per shop and keep premium emoji."""

from __future__ import annotations

import unittest

from aiogram.types import MessageEntity
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, Plan
from app.services.bot_setting_values import wants_default_text
from app.services.checkout_summary import checkout_summary
from app.services.bot_texts import INVOICE
from app.services.rich_text import is_message_rich_key, pack_rich_text, pack_setting_from_message, utf16_len
from app.services.users import clear_settings_cache, set_setting
from tests.postgres_support import add_shop_users, scoped_async_engine

SHOP_A = 41
SHOP_B = 42


def premium(text: str, emoji: str, emoji_id: str) -> str:
    offset = utf16_len(text[: text.index(emoji)])
    return pack_rich_text(
        text, [MessageEntity(type="custom_emoji", offset=offset, length=utf16_len(emoji), custom_emoji_id=emoji_id)]
    )


class CheckoutInvoiceTextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        clear_settings_cache()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(sessions, SHOP_A, SHOP_B)
        self.session = sessions()
        self.session.add_all([
            BotUser(id=1, telegram_id=101, referral_code="u1", role="user"),
            Plan(id=1, name="ماهانه", price=210_000, duration_days=30, data_limit_gb=30, is_active=True),
        ])
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.session.close()
        await self.engine.dispose()

    async def invoice(self, *, shop_id: int | None, quantity: int = 1) -> tuple[Order, str]:
        order = Order(user_id=1, plan_id=1, amount=210_000 * quantity, quantity=quantity, reseller_id=shop_id)
        self.session.add(order)
        await self.session.commit()
        clear_settings_cache()
        return order, await checkout_summary(self.session, order, currency="تومان")

    async def test_without_edits_the_invoice_reads_as_before(self) -> None:
        order, text = await self.invoice(shop_id=None)
        self.assertIn(f"<b>🧾 سفارش #{order.id}</b>", text)
        self.assertIn("‏💎 <b>پلن:</b> <b>ماهانه</b>", text)
        self.assertIn("‏⏱ <b>مدت:</b>", text)
        self.assertIn("‏💰 <b>مبلغ قابل پرداخت:</b>", text)

    async def test_bulk_rows_keep_the_per_service_wording(self) -> None:
        order, text = await self.invoice(shop_id=None, quantity=2)
        self.assertIn(f"<b>🧾 سفارش عمده #{order.id}</b>", text)
        self.assertIn("‏⏱ <b>مدت هر سرویس:</b>", text)
        self.assertIn("‏🔢 <b>تعداد:</b> <b>2</b>", text)

    async def test_a_shop_label_and_title_keep_premium_emoji(self) -> None:
        await set_setting(self.session, "checkout_label_amount", premium("💸 جمع کل", "💸", "71"), reseller_id=SHOP_A)
        await set_setting(self.session, "checkout_title", premium("🛒 فاکتور {order_id}", "🛒", "72"), reseller_id=SHOP_A)
        order, text = await self.invoice(shop_id=SHOP_A)
        self.assertIn('‏<tg-emoji emoji-id="71">💸</tg-emoji> <b>جمع کل:</b>', text)
        self.assertIn(f'<b><tg-emoji emoji-id="72">🛒</tg-emoji> فاکتور {order.id}</b>', text)
        self.assertNotIn("RICH1", text)

    async def test_hostile_label_text_is_escaped(self) -> None:
        await set_setting(self.session, "checkout_label_plan", "<i>پلن</i> & <a href='x'>", reseller_id=SHOP_A)
        _order, text = await self.invoice(shop_id=SHOP_A)
        self.assertIn("&lt;i&gt;پلن&lt;/i&gt; &amp; &lt;a href='x'&gt;:", text)
        self.assertNotIn("<i>", text)

    async def test_another_shops_labels_never_reach_the_invoice(self) -> None:
        await set_setting(self.session, "checkout_label_amount", "مبلغ فروشگاه ب", reseller_id=SHOP_B)
        await set_setting(self.session, "checkout_label_amount", "مبلغ پلتفرم")
        _order, shop_a_text = await self.invoice(shop_id=SHOP_A)
        self.assertIn("💰 <b>مبلغ قابل پرداخت:</b>", shop_a_text)
        self.assertNotIn("فروشگاه ب", shop_a_text)
        self.assertNotIn("مبلغ پلتفرم", shop_a_text)
        _order, shop_b_text = await self.invoice(shop_id=SHOP_B)
        self.assertIn("<b>مبلغ فروشگاه ب:</b>", shop_b_text)

    async def test_a_blank_label_falls_back_to_the_default(self) -> None:
        await set_setting(self.session, "checkout_label_volume", "  ", reseller_id=SHOP_A)
        _order, text = await self.invoice(shop_id=SHOP_A)
        self.assertIn("‏📦 <b>حجم:</b>", text)


class CheckoutTextSettingTests(unittest.TestCase):
    def test_every_invoice_text_keeps_premium_emoji_when_saved_in_the_bot(self) -> None:
        message = type("Msg", (), {})()
        message.text = "⭐ مبلغ"
        message.entities = [MessageEntity(type="custom_emoji", offset=0, length=1, custom_emoji_id="9")]
        for key in (text.key for text in INVOICE.texts):
            with self.subTest(key=key):
                self.assertTrue(is_message_rich_key(key))
                self.assertIn('"custom_emoji_id":"9"', pack_setting_from_message(key, message))

    def test_typing_default_restores_the_built_in_text(self) -> None:
        self.assertTrue(wants_default_text("checkout_title", "پیش‌فرض"))


if __name__ == "__main__":
    unittest.main()
