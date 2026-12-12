"""Cashback as gift volume or days: one gift per order, inside its own shop, apart from money cashback."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from jinja2 import ChainableUndefined
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.cashback_pages import rule_from_form, settings_from_form
from app.bot.marketing_panels import cashback_panel
from app.db.models import Base, BotUser, CashbackGrant, CashbackRule, Order, OrderStatus, Plan, RewardGrant
from app.services.cashback import grant_for_order, quote_cashback
from app.services.cashback_customer import customer_cashback
from app.services.cashback_gifts import gift_for_order
from app.services.cashback_rules import CashbackSettings, load_settings, save_settings
from app.services.numbers import normalize_digits
from app.services.reward_grants import cancel_after_void
from app.services.service_cancellation_settings import WINDOW_DAYS_KEY
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
SHOP_A, SHOP_B, BUYER = 5, 6, 9
VOLUME_RULE, DAYS_RULE, MONEY_RULE, OTHER_SHOP_RULE = 1, 2, 3, 4
GIFT_FORM = {"name": "هدیه", "mode": "volume", "gift_amount": "5", "event_new": "1", "allow_with_discount": "1"}


class FormTests(unittest.TestCase):
    def test_gift_rule_keeps_only_the_fields_that_apply(self) -> None:
        data = rule_from_form({**GIFT_FORM, "max_per_order": "999", "customer_max_amount": "5", "percent": "50",
                               "customer_max_count": "2"})
        self.assertEqual((data.mode, data.gift_amount, data.percent_bps, data.fixed_amount), ("volume", 5, 0, 0))
        self.assertEqual((data.max_per_order, data.customer_max_amount, data.customer_max_count), (None, None, 2))
        self.assertEqual(rule_from_form({**GIFT_FORM, "mode": "duration", "gift_amount": "30"}).gift_amount, 30)

    def test_hostile_gift_rules_are_refused(self) -> None:
        for extra in ({"gift_amount": "0"}, {"gift_amount": "501"}, {"mode": "duration", "gift_amount": "366"},
                      {"gift_amount": "abc"}, {"gift_amount": "-3"}, {"event_topup": "1"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                rule_from_form({**GIFT_FORM, **extra})

    def test_unknown_mode_falls_back_to_percent(self) -> None:
        self.assertEqual(rule_from_form({**GIFT_FORM, "mode": "service", "percent": "10"}).mode, "percent")

    def test_gift_deadline_setting(self) -> None:
        self.assertEqual(settings_from_form({"gift_expire_days": "۱۰"}).gift_expire_days, 10)
        self.assertEqual(settings_from_form({}).gift_expire_days, 30)
        for raw in ("0", "366", "x"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                settings_from_form({"gift_expire_days": raw})


class GiftCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=5, referral_code="a", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=6, referral_code="b", role="reseller"),
                BotUser(id=BUYER, telegram_id=9, referral_code="c"),
                CashbackRule(id=VOLUME_RULE, shop_id=SHOP_A, name="gb", mode="volume", gift_amount=5, priority=5),
                CashbackRule(id=DAYS_RULE, shop_id=SHOP_A, name="days", mode="duration", gift_amount=7, priority=1),
                CashbackRule(id=OTHER_SHOP_RULE, shop_id=SHOP_B, name="b", mode="volume", gift_amount=50),
                Plan(id=3, name="plan", price=100_000, owner_reseller_id=SHOP_A),
            ])
            await session.flush()
            for n in range(1, 5):
                session.add(Order(id=n, user_id=BUYER, plan_id=3, amount=100_000, reseller_id=SHOP_A,
                                  status=OrderStatus.DELIVERED.value, payment_method="card"))
            await session.commit()
            for key, value in (("cashback_enabled", "1"), ("cashback_hold_hours", "24"),
                               ("cashback_gift_expire_days", "10")):
                await set_setting(session, key, value, reseller_id=SHOP_A)
            await set_setting(session, WINDOW_DAYS_KEY, "3", reseller_id=SHOP_A)
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def gift(self, order_id: int, at: datetime = NOW) -> RewardGrant | None:
        async with self.Session() as session:
            return await gift_for_order(session, await session.get(Order, order_id), now=at)

    async def gifts(self) -> list[RewardGrant]:
        async with self.Session() as session:
            return list((await session.scalars(select(RewardGrant).order_by(RewardGrant.id))).all())

    async def edit_rule(self, rule_id: int, **values: object) -> None:
        async with self.Session() as session:
            rule = await session.get(CashbackRule, rule_id)
            for key, value in values.items():
                setattr(rule, key, value)
            await session.commit()


class IssueTests(GiftCase):
    async def test_first_rule_by_priority_gives_one_gift_held_through_the_cancellation_window(self) -> None:
        await self.gift(1)
        await self.gift(1)
        [grant] = await self.gifts()
        self.assertEqual((grant.source, grant.kind, grant.amount, grant.status), ("cashback", "volume", 5, "pending"))
        self.assertEqual((grant.source_order_id, grant.source_rule_id, grant.shop_id), (1, VOLUME_RULE, SHOP_A))
        self.assertEqual(grant.available_at, NOW + timedelta(days=3))
        self.assertEqual(grant.expires_at, NOW + timedelta(days=13))

    async def test_concurrent_deliveries_issue_one_gift(self) -> None:
        await asyncio.gather(*(self.gift(2) for _ in range(4)), return_exceptions=True)
        self.assertEqual(len(await self.gifts()), 1)

    async def test_gift_rules_never_pay_money(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await quote_cashback(session, await session.get(Order, 1), at=NOW), (None, 0))
            self.assertIsNone(await grant_for_order(session, await session.get(Order, 1), now=NOW))

    async def test_money_and_gift_rules_are_counted_apart(self) -> None:
        async with self.Session() as session:
            session.add(CashbackRule(id=MONEY_RULE, shop_id=SHOP_A, name="10%", percent_bps=1000))
            await session.commit()
            money = await grant_for_order(session, await session.get(Order, 1), now=NOW)
        await self.gift(1)
        self.assertEqual(money.amount, 10_000)
        self.assertEqual([g.amount for g in await self.gifts()], [5])

    async def test_monthly_count_moves_to_the_next_rule(self) -> None:
        await self.edit_rule(VOLUME_RULE, customer_max_count=1)
        await self.gift(1)
        await self.gift(2)
        self.assertEqual([(g.kind, g.amount) for g in await self.gifts()], [("volume", 5), ("duration", 7)])

    async def test_disabled_cashback_undelivered_and_unmatched_orders_earn_nothing(self) -> None:
        await self.edit_rule(VOLUME_RULE, events="renew")
        await self.edit_rule(DAYS_RULE, enabled=False)
        self.assertIsNone(await self.gift(1))
        await self.edit_rule(DAYS_RULE, enabled=True)
        async with self.Session() as session:
            order = await session.get(Order, 2)
            order.status = OrderStatus.PAID.value
            await session.commit()
        self.assertIsNone(await self.gift(2))
        async with self.Session() as session:
            await set_setting(session, "cashback_enabled", "0", reseller_id=SHOP_A)
            await session.commit()
        self.assertIsNone(await self.gift(3))
        self.assertEqual(await self.gifts(), [])

    async def test_another_shops_rule_never_applies(self) -> None:
        await self.edit_rule(VOLUME_RULE, enabled=False)
        await self.edit_rule(DAYS_RULE, enabled=False)
        self.assertIsNone(await self.gift(1))

    async def test_a_void_cancels_the_unused_gift(self) -> None:
        await self.gift(1)
        async with self.Session() as session:
            await cancel_after_void(session, order_id=1, reason="void")
        self.assertEqual([g.status for g in await self.gifts()], ["cancelled"])
        async with self.Session() as session:
            self.assertEqual(list(await session.scalars(select(CashbackGrant))), [])


class DisplayTests(GiftCase):
    async def test_customer_sees_the_gift_offer(self) -> None:
        async with self.Session() as session:
            data = await customer_cashback(session, BUYER, shop_id=SHOP_A, now=NOW)
        gifts = {offer.name: offer.gift for offer in data.offers}
        self.assertEqual(gifts["gb"], "۵ گیگابایت")
        self.assertEqual(gifts["days"], "۷ روز")

    async def test_settings_keep_the_gift_deadline_per_shop(self) -> None:
        async with self.Session() as session:
            await save_settings(session, SHOP_B, CashbackSettings(True, "best", 24, 0, gift_expire_days=60))
            self.assertEqual((await load_settings(session, SHOP_B)).gift_expire_days, 60)
            self.assertEqual((await load_settings(session, SHOP_A)).gift_expire_days, 10)

    def test_owner_bot_panel_shows_the_gift(self) -> None:
        rule = SimpleNamespace(id=7, name="g", mode="duration", gift_amount=30, enabled=True)
        text, _markup = cashback_panel(CashbackSettings(True, "best", 24, 0), [rule])
        self.assertIn("30روزهدیه", normalize_digits(text))  # normalize_digits also drops spaces

    def test_rule_list_shows_the_gift(self) -> None:
        from app.api.app import templates

        env = templates.env.overlay(undefined=ChainableUndefined)
        rule = SimpleNamespace(id=3, name="<b>g</b>", mode="volume", gift_amount=5, percent_bps=0, fixed_amount=0,
                               max_per_order=None, events="new", first_purchase_only=False, enabled=True,
                               min_order_amount=0, priority=0, customer_max_count=None, customer_max_amount=None,
                               allow_with_discount=True)
        html = env.get_template("cashback.html").render(
            request=SimpleNamespace(query_params={}, url=SimpleNamespace(path="/cashback"), cookies={}),
            staff={"role": "admin"}, rules=[rule], settings=CashbackSettings(True, "best", 24, 0), budget_used=0,
            csrf_token="t", gift_max={"volume": 500, "duration": 365},
        )
        self.assertIn("۵ گیگابایت هدیه", html)
        self.assertNotIn("<b>g</b>", html)


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        path = ROOT / "alembic/versions/0169_cashback_gifts.py"
        spec = importlib.util.spec_from_file_location("cashback_gifts_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE cashback_rules (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE reward_grants (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO cashback_rules (id) VALUES (1)"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            self.assertEqual(conn.execute(sa.text("SELECT gift_amount FROM cashback_rules")).scalar(), 0)
            self.assertIn("source_rule_id", {c["name"] for c in sa.inspect(conn).get_columns("reward_grants")})
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertNotIn("gift_amount", {c["name"] for c in sa.inspect(conn).get_columns("cashback_rules")})
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM cashback_rules")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
