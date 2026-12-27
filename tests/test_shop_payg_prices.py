"""The owner's own PAYG price for one representative: who may set it, where it counts and what it leaves alone."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from fastapi import FastAPI

from app.api.shop_payg_price_pages import (
    OWNER_ONLY,
    first_prices_from_form,
    own_price_context,
    prices_from_form,
    register_shop_payg_price_pages,
)
from app.bot.handlers import shop_payg_prices_bot as bot
from app.bot.keyboards import admin_reseller_actions
from app.db.models import BotUser, OrgPrincipal, ResellerPlan, ResellerProfile, Role
from app.services.billing import GB, usage_price_per_gb
from app.services.payg_charges import quote_for_shop
from app.services.payg_pricing import ChargeEvent, PaygPriceError, ServiceChange
from app.services.prepaid_shares import price_for_children
from app.services.representative_unification import attach_shop_package_to_principal
from app.services.shop_payg_price_notice import notify_price_change
from app.services.shop_payg_prices import FirstPrices, ShopPrices, price_history, set_shop_prices, shop_prices
from tests.postgres_support import scoped_sync_engine
from tests.test_payg_rate_changes import OTHER, ROOT, SHOP, UPFRONT, USAGE, RateChangeCase

OWNER = {"role": "admin", "username": "owner", "org_depth": 0, "org_principal_id": 1}
SALE = ServiceChange(ChargeEvent.CREATE, data_limit_bytes=10 * GB, days=30)


class OwnPriceCase(RateChangeCase):
    async def own(self, shop: int = SHOP, actor: str = "owner", **prices: int | None) -> bool:
        async with self.Session() as session:
            return await set_shop_prices(session, await session.get(ResellerProfile, shop), ShopPrices(**prices), actor=actor)

    async def ask(self, call, shop: int = SHOP, *args: object) -> object:
        async with self.Session() as session:
            return await call(session, await session.get(ResellerProfile, shop), *args)


class WhereItCountsTests(OwnPriceCase):
    async def test_usage_after_the_change_costs_the_own_price_for_that_shop_only(self) -> None:
        await self.tick(10)
        await self.tick(10, OTHER)
        self.assertTrue(await self.own(price_per_gb=700))
        for used in (20, 30):
            await self.tick(used)
            await self.tick(used, OTHER)
        self.assertEqual(await self.wallet(), 1_000_000 - 20_000 - 7_000)
        self.assertEqual(await self.wallet(OTHER), 970_000)

    async def test_a_package_price_change_does_not_touch_it_and_removing_it_follows_the_package(self) -> None:
        await self.own(price_per_gb=700)
        await self.rate(3000)
        self.assertEqual(await self.ask(usage_price_per_gb), 700)
        await self.own()
        self.assertEqual(await self.ask(usage_price_per_gb), 3000)

    async def test_sales_and_volume_for_sub_representatives_use_it(self) -> None:
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        await self.own(price_per_gb=2000)
        self.assertEqual((await self.ask(quote_for_shop, SHOP, SALE)).amount, 20_000)
        self.assertEqual(await self.ask(price_for_children), 2000)
        await self.set(ResellerProfile, SHOP, plan_id=USAGE)
        self.assertEqual(await self.ask(price_for_children), 2000)

    async def test_user_and_unlimited_prices_replace_the_packages(self) -> None:
        await self.set(ResellerPlan, UPFRONT, payg_basis="user_traffic", payg_user_price=900)
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        unlimited = ServiceChange(ChargeEvent.CREATE, data_limit_bytes=0, days=30)
        with self.assertRaises(PaygPriceError):
            await self.ask(quote_for_shop, SHOP, unlimited)
        await self.own(price_per_gb=100, user_price=50, unlimited_price=8000)
        self.assertEqual((await self.ask(quote_for_shop, SHOP, SALE)).amount, 1050)
        self.assertEqual((await self.ask(quote_for_shop, SHOP, unlimited)).amount, 8050)


class SavingTests(OwnPriceCase):
    async def test_a_representative_made_again_follows_the_package_and_the_history_stays(self) -> None:
        await self.own(price_per_gb=700)
        await self.own(OTHER, price_per_gb=800)
        await self.make_again(watermark_gb=0)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.made_again)
            self.assertEqual(await usage_price_per_gb(session, profile), 1000)
            self.assertEqual([(one.old, one.new) for one in await price_history(session, SHOP)], [(700, None), (None, 700)])
        self.assertEqual(await self.ask(usage_price_per_gb, OTHER), 800)

    async def test_a_shop_attached_to_a_panel_admin_again_follows_the_package(self) -> None:
        await self.own(price_per_gb=700)
        async with self.Session() as session:
            await session.delete(await session.get(ResellerProfile, SHOP))
            principal = OrgPrincipal(id=50, depth=1, status="active")
            session.add(principal)
            await session.commit()
            with patch("app.services.resellers.get_or_create_pg_linked_bot_user",
                       AsyncMock(return_value=await session.get(BotUser, SHOP))):
                await attach_shop_package_to_principal(session, principal, pg_username="again")
            await session.commit()
            self.assertTrue((await shop_prices(session, SHOP)).is_empty)

    async def test_the_history_names_every_step_and_an_equal_save_adds_none(self) -> None:
        await self.own(price_per_gb=700)
        self.assertFalse(await self.own(price_per_gb=700))
        await self.own(actor="tg:5", price_per_gb=900)
        await self.own()
        async with self.Session() as session:
            history = await price_history(session, SHOP)
            self.assertEqual(await price_history(session, OTHER), [])
        self.assertEqual([(one.old, one.new, one.changed_by) for one in history],
                         [(900, None, "owner"), (700, 900, "tg:5"), (None, 700, "owner")])

    async def test_bad_prices_are_refused(self) -> None:
        for value in (0, -5, True, 2_000_000_001, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await self.own(price_per_gb=value)
        for raw in ("0", "-5", "abc", "nan", "3000000000"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                prices_from_form({"own_price_per_gb": raw}, ShopPrices())
        self.assertEqual(prices_from_form({"own_price_per_gb": "۷۰۰"}, ShopPrices(user_price=5)), ShopPrices(700, 5))

    async def test_a_fixed_shop_and_one_priced_by_its_parent_have_none(self) -> None:
        await self.set(ResellerProfile, SHOP, billing_mode="fixed")
        await self.set(ResellerProfile, OTHER, child_plan_id=4)
        for shop in (SHOP, OTHER):
            with self.subTest(shop=shop), self.assertRaises(ValueError):
                await self.own(shop, price_per_gb=700)
            self.assertIsNone(await self.ask(own_price_context, shop, OWNER))


class OwnerFormTests(OwnPriceCase):
    async def post(self, staff: dict, form: dict, shop: int = SHOP) -> str:
        app = FastAPI()
        register_shop_payg_price_pages(app, require_admin=lambda: {}, get_db=lambda: None)
        save = next(route.endpoint for route in app.routes if getattr(route, "path", "").endswith("/payg-prices"))
        async with self.Session() as session:
            with patch("app.api.shop_payg_price_pages.notify_price_change", AsyncMock()) as self.notice:
                answer = await save(shop, SimpleNamespace(form=AsyncMock(return_value=form)), staff=staff, session=session)
        return answer.headers["location"]

    async def current(self) -> ShopPrices:
        async with self.Session() as session:
            return await shop_prices(session, SHOP)

    async def test_the_owner_saves_and_the_representative_is_told_once(self) -> None:
        self.assertIn("ok=", await self.post(OWNER, {"own_price_per_gb": "700"}))
        self.notice.assert_awaited_once()
        self.assertIn("ok=", await self.post(OWNER, {"own_price_per_gb": "700"}))
        self.notice.assert_not_awaited()
        self.assertEqual(await self.current(), ShopPrices(700))

    async def test_nobody_else_can(self) -> None:
        for staff in ({"role": "admin", "username": "x"}, {"role": "reseller", "reseller_id": SHOP, "username": "shop"}, {}):
            with self.subTest(staff=staff):
                self.assertIn("err=", await self.post(staff, {"own_price_per_gb": "1"}))
        self.assertEqual(await self.current(), ShopPrices())

    async def test_only_what_the_package_bills_is_taken_while_making_one(self) -> None:
        payg = ResellerPlan(billing_mode="payg", price_per_gb=5, payg_basis="traffic")
        form = {"own_price_per_gb": "700", "own_user_price": "9"}
        self.assertEqual(first_prices_from_form(form, payg, OWNER), FirstPrices(ShopPrices(700), "owner"))
        self.assertIsNone(first_prices_from_form({}, payg, OWNER))
        with self.assertRaisesRegex(ValueError, OWNER_ONLY):
            first_prices_from_form(form, payg, {"role": "admin"})
        with self.assertRaises(ValueError):
            first_prices_from_form({"own_price_per_gb": "0"}, payg, OWNER)
        # The forms hide a field the package does not bill, and still send it.
        by_user = ResellerPlan(billing_mode="payg", payg_basis="user", payg_user_price=5)
        self.assertEqual(first_prices_from_form(form, by_user, OWNER).prices, ShopPrices(user_price=9))
        for plan in (None, ResellerPlan(billing_mode="fixed")):
            self.assertIsNone(first_prices_from_form(form, plan, OWNER))

    async def test_the_representative_reads_the_prices_in_force(self) -> None:
        await self.own(price_per_gb=700)
        with patch("app.services.billing_alerts._send", AsyncMock()) as send:
            await self.ask(notify_price_change)
        self.assertEqual(send.await_args.args[2], [SHOP])
        self.assertIn("700", send.await_args.args[3])
        with patch("app.services.billing_alerts._send", AsyncMock(side_effect=OSError("down"))):
            await self.ask(notify_price_change)


class BotTests(OwnPriceCase):
    def test_the_card_offers_it_only_where_it_counts(self) -> None:
        def callbacks(**flags: bool) -> list[str]:
            return [b.callback_data for row in admin_reseller_actions(9, **flags).inline_keyboard for b in row]

        self.assertIn("adm:resellers:rate:9", callbacks(own_prices=True))
        self.assertNotIn("adm:resellers:rate:9", callbacks())

    async def type(self, text: str, role: str = Role.ADMIN.value) -> SimpleNamespace:
        message = SimpleNamespace(text=text, answer=AsyncMock())
        state = SimpleNamespace(clear=AsyncMock(), get_data=AsyncMock(
            return_value={"shop_price_user_id": SHOP, "shop_price_field": "price_per_gb"}))
        is_owner = role == Role.ADMIN.value
        async with self.Session() as session:
            with patch.object(bot, "notify_price_change", AsyncMock()), patch.object(bot, "finish_text_step", AsyncMock()), \
                    patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=is_owner)), \
                    patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)):
                await bot.save_price(message, state, session=session, db_user=BotUser(id=1, telegram_id=1, role=role))
            self.now = await shop_prices(session, SHOP)
        return message

    async def test_a_typed_price_and_the_package_button(self) -> None:
        await self.type("۷۰۰")
        self.assertEqual(self.now, ShopPrices(700))
        message = await self.type("0")
        message.answer.assert_awaited_once()
        self.assertEqual(self.now, ShopPrices(700))
        await self.type("5", role=Role.USER.value)
        self.assertEqual(self.now, ShopPrices(700))
        await self.type(bot.PACKAGE_ANSWER.value)
        self.assertEqual(self.now, ShopPrices())

    async def test_the_screen_escapes_who_changed_it_and_lists_what_the_package_bills(self) -> None:
        await self.own(actor="<b>x", price_per_gb=700)
        text, markup = await self.ask(bot.prices_screen)
        self.assertNotIn("<b>x", text)
        data = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertEqual(data, [f"adm:resellers:rate:g:{SHOP}", f"adm:resellers:view:{SHOP}"])


class OwnPriceMigrationTests(unittest.TestCase):
    def test_a_filled_database_goes_up_twice_and_down(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        path = Path(ROOT) / "alembic/versions/0208_shop_payg_prices.py"
        spec = importlib.util.spec_from_file_location("own_prices", path)
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO bot_users VALUES (1)"))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO shop_payg_prices (shop_id, price_per_gb) VALUES (1, 7)"))
            migration.upgrade()
            self.assertEqual(conn.execute(sa.text("SELECT price_per_gb FROM shop_payg_prices")).scalar(), 7)
            migration.downgrade()
            migration.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("shop_payg_prices"))
            self.assertEqual(conn.execute(sa.text("SELECT id FROM bot_users")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
