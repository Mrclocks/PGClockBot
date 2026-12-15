"""New gift codes and catalog discounts from the owner and shop bots.

The forms save through the web forms' services: a repeated «ثبت» creates one code or one
discount, a shop can target only its own plans, and every row belongs to the signed-in shop.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.feature_actor import FeatureActor
from app.bot.form_wizard import REQUEST_KEY, start_callback
from app.bot.handlers import marketing_create_bot as create
from app.bot.marketing_panels import gift_codes_panel
from app.db.models import Base, BotUser, CatalogDiscount, ChargeCode, Plan
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 2, 3
KEY = "ab" * 16


def _actor(shop_id: int, permission: str, action: str) -> FeatureActor:
    staff = {"role": "reseller", "bot_user_id": shop_id, "permissions": [permission]}
    return FeatureActor(staff=staff, shop_id=shop_id, shop_action=action)


class GiftRuleTests(unittest.TestCase):
    def test_zero_means_no_limit_and_wallet_codes_drop_discount_fields(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        wallet = create.gift_rules({"kind": "wallet", "amount": 5000, "percent": 50, "first_only": "1",
                                    "max_uses": 3, "per_user": 0, "expire_days": 0}, now=now)
        self.assertEqual((wallet["amount"], wallet["percent"], wallet["first_purchase_only"]), (5000, 0, False))
        self.assertIsNone(wallet["max_uses_per_user"])
        self.assertIsNone(wallet["expires_at"])
        discount = create.gift_rules({"kind": "discount", "percent": 20, "max_discount": 0, "first_only": "1",
                                      "max_uses": 1, "per_user": 1, "expire_days": 2}, now=now)
        self.assertEqual((discount["amount"], discount["percent"]), (0, 20))
        self.assertIsNone(discount["max_discount_toman"])
        self.assertTrue(discount["first_purchase_only"])
        self.assertEqual(discount["expires_at"].day, 3)

    def test_code_text_and_auto_code(self) -> None:
        self.assertEqual(create._code(" -"), "")
        self.assertEqual(create._code("ab c12"), "ABC12")
        with self.assertRaises(ValueError):
            create._code("ab")
        self.assertEqual(create.auto_code(KEY), "GIFT-ABABABABAB")

    def test_the_gift_list_offers_the_form(self) -> None:
        _text, markup = gift_codes_panel([], {}, action_prefix="res", create_callback=start_callback(create.GIFT_CODE_WIZARD))
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("wz:gc_new:go", callbacks)


class _Database(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9902, referral_code="mca", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9903, referral_code="mcb", role="reseller"),
            ])
            await session.flush()
            session.add_all([
                Plan(id=11, name="A plan", price=1000, owner_reseller_id=SHOP_A),
                Plan(id=12, name="B plan", price=1000, owner_reseller_id=SHOP_B),
                Plan(id=13, name="A trial", price=0, owner_reseller_id=SHOP_A, is_trial=True),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()


class GiftCodeCreateTests(_Database):
    VALUES = {"kind": "wallet", "amount": 10000, "max_uses": 1, "per_user": 0, "expire_days": 7, "code": "",
              REQUEST_KEY: KEY}

    async def test_a_repeated_save_creates_one_code_for_the_signed_in_shop(self) -> None:
        actor = _actor(SHOP_A, "gift_codes", "res_gift_codes")
        async with self.sessions() as session:
            done = await create._create_gift_code(session, actor, dict(self.VALUES))
            with self.assertRaises(ValueError):
                await create._create_gift_code(session, actor, dict(self.VALUES))
        self.assertIn("GIFT-ABABABABAB", done)
        async with self.sessions() as session:
            rows = list((await session.scalars(select(ChargeCode))).all())
        self.assertEqual([(row.code, row.reseller_id) for row in rows], [("GIFT-ABABABABAB", SHOP_A)])

    async def test_a_typed_code_is_escaped_in_the_reply(self) -> None:
        actor = _actor(SHOP_A, "gift_codes", "res_gift_codes")
        async with self.sessions() as session:
            done = await create._create_gift_code(session, actor, {**self.VALUES, "code": "A<B>C"})
        self.assertNotIn("<B>", done)


class DiscountCreateTests(_Database):
    def values(self, **extra) -> dict:
        return {"title": "<b>sale</b>", "scope": "all", "mode": "temporary", "kind": "percent", "percent": 10,
                "hours": 24, "notify": "0", REQUEST_KEY: KEY, **extra}

    async def count(self) -> int:
        async with self.sessions() as session:
            return int(await session.scalar(select(func.count()).select_from(CatalogDiscount)))

    async def test_a_repeated_save_creates_one_discount(self) -> None:
        actor = _actor(SHOP_A, "catalog_discounts", "res_discounts")
        async with self.sessions() as session:
            done = await create._create_discount(session, actor, self.values())
            await create._create_discount(session, actor, self.values())
        self.assertNotIn("<b>sale</b>", done)
        self.assertEqual(await self.count(), 1)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(CatalogDiscount.reseller_id)), SHOP_A)

    async def test_plan_choices_list_only_the_shops_sellable_plans(self) -> None:
        async with self.sessions() as session:
            choices = await create._plan_choices(session, _actor(SHOP_A, "catalog_discounts", "res_discounts"), {})
        self.assertEqual([choice.value for choice in choices], ["11"])

    async def test_another_shops_plan_is_refused(self) -> None:
        actor = _actor(SHOP_A, "catalog_discounts", "res_discounts")
        async with self.sessions() as session:
            with self.assertRaises(ValueError):
                await create._create_discount(session, actor, self.values(scope="plan", plan="12"))
        self.assertEqual(await self.count(), 0)

    async def test_staff_without_the_permission_is_refused(self) -> None:
        actor = _actor(SHOP_A, "gift_codes", "res_discounts")
        async with self.sessions() as session:
            with self.assertRaises(ValueError):
                await create._create_discount(session, actor, self.values())
        self.assertEqual(await self.count(), 0)


if __name__ == "__main__":
    unittest.main()
