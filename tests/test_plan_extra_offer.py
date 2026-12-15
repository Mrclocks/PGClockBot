"""«خرید حجم/زمان اضافه» of a customer plan, set from the bot with the web form's own rules."""

from __future__ import annotations

import unittest

from sqlalchemy import select

from app.db.models import BotUser, Plan, ServiceAddonPack
from app.services.plan_extra_offer import ExtraOffer, parse_sizes, save_extra_offer, with_change
from tests.postgres_support import PostgresTestCase
from tests.test_bot_plan_management import PlansChatCase

OWNER_STAFF = {"role": "admin", "is_owner": True, "principal_kind": "owner"}


class ParseSizesTests(unittest.TestCase):
    def test_persian_digits_commas_and_spaces(self) -> None:
        self.assertEqual(parse_sizes("۵۰، 10 ,20, 10", maximum=100), (10, 20, 50))

    def test_zero_means_no_packs(self) -> None:
        self.assertEqual(parse_sizes("0", maximum=100), ())

    def test_wrong_sizes_are_refused(self) -> None:
        for text in ("-5", "abc", "1.5", "101", ",".join(str(n) for n in range(1, 30))):
            with self.assertRaises(ValueError, msg=text):
                parse_sizes(text, maximum=100)

    def test_a_negative_price_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            with_change(ExtraOffer(allow=True, gb_price=0, month_price=0), "gbp", "-10")


class SaveExtraOfferTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([
                BotUser(id=900, telegram_id=9000, referral_code="s900", role="reseller"),
                BotUser(id=901, telegram_id=9001, referral_code="s901", role="reseller"),
            ])
            await session.flush()
            session.add(Plan(id=51, name="Shop", price=10, duration_days=30, owner_reseller_id=900, is_active=True))
            await session.commit()

    def shop_staff(self, shop_id: int) -> dict:
        return {"role": "reseller", "bot_user_id": shop_id, "reseller_id": shop_id}

    async def packs(self, session) -> list[ServiceAddonPack]:
        rows = await session.scalars(select(ServiceAddonPack).where(ServiceAddonPack.plan_id == 51))
        return sorted(rows.all(), key=lambda pack: (pack.kind, pack.amount))

    async def test_packs_are_priced_from_the_rates_and_repriced_when_a_rate_changes(self) -> None:
        offer = ExtraOffer(allow=True, gb_price=1000, month_price=50_000, volume_gb=(10, 20), months=(1,))
        async with self.Session() as session:
            plan = await session.get(Plan, 51)
            await save_extra_offer(session, self.shop_staff(900), plan, offer)
            await session.commit()
            self.assertEqual(sorted(int(p.price) for p in await self.packs(session)), [10_000, 20_000, 50_000])
            await save_extra_offer(session, self.shop_staff(900), plan, with_change(offer, "gbp", "2000"))
            await session.commit()
            prices = sorted(int(p.price) for p in await self.packs(session))
        self.assertEqual(prices, [20_000, 40_000, 50_000])

    async def test_switching_off_removes_every_pack(self) -> None:
        offer = ExtraOffer(allow=True, gb_price=1000, month_price=0, volume_gb=(10,))
        async with self.Session() as session:
            plan = await session.get(Plan, 51)
            await save_extra_offer(session, self.shop_staff(900), plan, offer)
            await save_extra_offer(session, self.shop_staff(900), plan, ExtraOffer(allow=False, gb_price=1000, month_price=0))
            await session.commit()
            self.assertEqual(await self.packs(session), [])
            self.assertFalse(plan.allow_buy_extra)

    async def test_another_shop_can_not_change_the_offer(self) -> None:
        async with self.Session() as session:
            plan = await session.get(Plan, 51)
            with self.assertRaises(ValueError):
                await save_extra_offer(session, self.shop_staff(901), plan, ExtraOffer(allow=True, gb_price=1, month_price=1))
            self.assertFalse(plan.allow_buy_extra)


class OwnerBotOfferFlowTests(PlansChatCase):
    async def test_the_owner_turns_the_offer_on_and_sets_packs(self) -> None:
        await self.press("adm:plan:view:21")
        await self.sim.tap("خرید حجم/زمان اضافه")
        await self.sim.tap("خریداران بتوانند")
        await self.sim.tap("قیمت هر گیگ")
        await self.sim.type("1500")
        await self.sim.tap("بسته‌های حجم")
        await self.sim.type("10، 30")
        async with self.sim.Session() as session:
            plan = await session.get(Plan, 21)
            prices = sorted(
                int(p.price) for p in await session.scalars(select(ServiceAddonPack).where(ServiceAddonPack.plan_id == 21))
            )
        self.assertTrue(plan.allow_buy_extra)
        self.assertEqual(plan.extra_gb_price, 1500)
        self.assertEqual(prices, [15_000, 45_000])
        self.assertIn("adm:plan:view:21", self.callbacks())


if __name__ == "__main__":
    unittest.main()
