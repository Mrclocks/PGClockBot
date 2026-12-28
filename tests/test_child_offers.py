"""What a shop's bot offers of sub-representation, to whom, and what the representative is told when it offers nothing."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, select, text, update

from app.bot import menu_nav
from app.bot.handlers import child_apply_bot as buyer
from app.bot.handlers import child_packages_bot
from app.bot.reply_keyboards import BTN_CHILD_APPLY
from app.db.models import BotUser, ChildPackage, PgAdminSubscription, ResellerPlan, ResellerProfile, ResellerSetting, Role
from app.services import child_offers, child_sales
from app.services.child_applications import ADMIN_NEEDS_NONE, HAS_SHOP, NO_ROOM_NOW, child_menu
from app.services.child_packages import PackageValues
from app.services.child_sales_fields import SELL_KEY
from app.services.representative_rights import NO_GB_PRICE, NOT_IN_PACKAGE, creation_refusal
from app.services.representative_share_changes import USERS_REQUIRED
from app.services.users import get_setting, set_setting
from tests.child_sales_case import SalesCase
from tests.postgres_support import scoped_sync_engine
from tests.test_child_applications_bot import BotSalesCase


class OfferCase(BotSalesCase):
    async def set_package(self, **values) -> None:
        await self.put(ChildPackage, self.offer, **values)

    async def set_parent(self, **values) -> None:
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == self.parent.shop_id).values(**values))
            await session.commit()

    async def one_place(self) -> None:
        async with self.Session() as session:
            plan = await session.scalar(select(ResellerPlan))
            plan.can_create_children, plan.max_children = True, 1
            await session.commit()
        await self.set_parent(plan_id=plan.id)

    async def admin(self) -> int:
        async with self.Session() as session:
            user = BotUser(telegram_id=9001, role=Role.ADMIN.value, full_name="مالک", referral_code="owner9001")
            session.add(user)
            await session.commit()
            return int(user.id)

    async def menu(self, user_id: int) -> str | None:
        async with self.Session() as session:
            return await child_menu(session, await session.get(BotUser, user_id), self.parent.shop_id)

    async def gap(self) -> str:
        async with self.Session() as session:
            return (await child_sales.sales_state(session, await self.staff())).gap


class WhoSeesItTests(OfferCase):
    async def test_the_preview_of_the_customer_menu_has_the_button(self) -> None:
        message = MagicMock(answer=AsyncMock())
        async with self.Session() as session:
            owner = await session.get(BotUser, self.parent.shop_id)
            await menu_nav.show_nav_keyboard(
                message, session, owner, menu_nav.NAV_USER_PREVIEW, text="x",
                is_reseller_bot=True, reseller_owner_id=self.parent.shop_id,
            )
        keyboard = message.answer.await_args.kwargs["reply_markup"].keyboard
        self.assertIn(BTN_CHILD_APPLY, [button.text for row in keyboard for button in row])

    async def test_the_platforms_admin_and_the_shops_owner_see_the_packages_but_cannot_buy(self) -> None:
        for user_id, refusal in ((await self.admin(), ADMIN_NEEDS_NONE), (self.parent.shop_id, HAS_SHOP)):
            with self.subTest(user_id=user_id):
                self.assertEqual(await self.menu(user_id), "buy")
                await self.home(user_id)
                self.assertIn(buyer.ONLOOKER, self.text())
                self.assertIn(f"resapply:plan:{self.offer}", self.buttons())
                callback = await self.tap(buyer.child_buy, f"resapply:buy:{self.offer}", user_id, state=self.state)
                self.assertEqual(callback.answer.await_args.args[0], refusal)
                with self.assertRaisesRegex(ValueError, refusal):
                    await self.ask(user_id)

    async def test_another_representative_still_gets_nothing(self) -> None:
        self.assertIsNone(await self.menu(self.other.shop_id))
        await self.home(self.other.shop_id)
        self.assertIn(HAS_SHOP, self.text())


class NoRoomTests(OfferCase):
    async def test_a_package_that_does_not_fit_is_not_offered(self) -> None:
        small = await self.package(PackageValues(name="کوچک", gb=5, users=5, price=1))
        await self.set_package(gb=100_000)
        await self.home()
        self.assertEqual(list(self.buttons()), [f"resapply:plan:{small}", "menu:home"])
        await self.put(ChildPackage, small, is_active=False)
        await self.home()
        self.assertIn(NO_ROOM_NOW, self.text())
        self.assertIn("گیگ است", await self.gap())

    async def test_what_open_requests_hold_is_not_offered_again(self) -> None:
        await self.set_package(gb=120)
        await SalesCase.pay(self, await self.ask())
        await self.home(await self.customer(502))
        self.assertIn(NO_ROOM_NOW, self.text())

    async def test_unlimited_users_below_a_limited_representative_are_named_as_the_reason(self) -> None:
        await self.set_package(users=0)
        self.assertEqual(await self.gap(), USERS_REQUIRED)

    async def test_volume_added_by_hand_in_the_panel_counts_as_free(self) -> None:
        await self.set_package(gb=250)
        self.assertNotEqual(await self.gap(), "")
        self.panel.add("rep", gb=400, users=100)
        self.assertEqual(await self.gap(), "")

    async def test_a_silent_panel_hides_nothing(self) -> None:
        self.panel.unreadable.add("rep")
        await self.home()
        self.assertIn(f"resapply:plan:{self.offer}", self.buttons())

    async def test_the_button_goes_with_the_last_place_but_stays_for_whoever_holds_it(self) -> None:
        await self.one_place()
        second = await self.customer(502)
        self.assertEqual(await self.menu(second), "buy")
        await self.ask()
        self.assertEqual(await self.menu(self.buyer), "buy", "it is the way back to the open request")
        self.assertIsNone(await self.menu(second))
        self.assertEqual(await self.gap(), child_offers.PLACES_HELD)

    async def test_a_sub_representative_renews_a_package_nobody_else_can_buy(self) -> None:
        await self.automatic()
        await SalesCase.pay(self, await self.ask(username="ali_shop"))
        await self.set_package(is_active=False)
        self.assertEqual(await self.menu(self.buyer), "own")
        await self.home()
        self.assertIn(buyer.RENEW, self.buttons())
        await SalesCase.pay(self, await self.ask_renewal())
        self.assertIsNone(await self.menu(await self.customer(503)))


class ReasonTests(OfferCase):
    async def refusal(self) -> str | None:
        async with self.Session() as session:
            return await creation_refusal(session, await self.shop_of(self.parent.shop_id))

    async def test_the_representative_is_told_what_is_missing(self) -> None:
        self.assertEqual(await self.gap(), "")
        await self.set_package(is_active=False)
        self.assertEqual(await self.gap(), child_sales.NO_PACKAGE_ON)
        await self.set_parent(can_create_children=False)
        self.assertEqual(await self.refusal(), NOT_IN_PACKAGE)

    async def test_an_ended_subscription_is_the_reason_before_the_switches(self) -> None:
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep").values(
                expires_at=text("now() - interval '1 day'")
            ))
            await session.commit()
        self.assertEqual(await self.gap(), child_sales.SUBSCRIPTION_STOPPED)

    async def test_a_usage_package_without_a_price_per_gigabyte_says_so(self) -> None:
        await self.set_parent(billing_mode="payg")
        with patch("app.services.representative_rights.price_for_children", AsyncMock(return_value=0)):
            self.assertEqual(await self.refusal(), NO_GB_PRICE)

    async def test_an_empty_wallet_of_a_usage_representative_offers_nothing(self) -> None:
        await self.set_parent(billing_mode="payg")
        with (
            patch("app.services.representative_rights.price_for_children", AsyncMock(return_value=1000)),
            patch("app.services.child_offers.price_for_children", AsyncMock(return_value=1000)),
            patch("app.services.child_offers.payg_spendable_for_charges", AsyncMock(return_value=10_000)),
        ):
            self.assertEqual(await self.gap(), child_offers.NOT_AFFORDABLE)


class SwitchTests(OfferCase):
    async def forget_choice(self) -> None:
        async with self.Session() as session:
            await session.execute(delete(ResellerSetting).where(ResellerSetting.key == SELL_KEY))
            await session.commit()

    async def test_a_shop_that_never_chose_sells(self) -> None:
        await self.forget_choice()
        self.assertEqual(await self.menu(self.buyer), "buy")

    async def test_one_tap_in_the_package_list_turns_it_on(self) -> None:
        async with self.Session() as session:
            await set_setting(session, SELL_KEY, "0", reseller_id=self.parent.shop_id)
        self.assertEqual(await self.gap(), child_sales.IS_TURNED_OFF)
        with patch.object(child_packages_bot, "present_nav_panel", self.shown):
            await self.tap(
                child_packages_bot.child_packages_cb, "rkpk", self.parent.shop_id, state=self.state, is_reseller_bot=True
            )
            self.assertIn(child_sales.IS_TURNED_OFF, self.text())
            self.assertIn(child_packages_bot.TURN_ON, self.buttons())
        await self.press(child_packages_bot.TURN_ON)
        self.assertEqual(await self.gap(), "")
        async with self.Session() as session:
            self.assertEqual(await get_setting(session, SELL_KEY, "", reseller_id=self.other.shop_id), "1")


class DefaultMigrationTests(unittest.TestCase):
    def test_only_shops_with_packages_and_no_choice_stay_off(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0218_child_sales_default.py"
        spec = importlib.util.spec_from_file_location("migration_0218", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE child_packages (id serial primary key, owner_shop_id integer)"))
            conn.execute(text(
                "CREATE TABLE reseller_settings (id serial primary key, reseller_user_id integer, key text, value text)"
            ))
            conn.execute(text("INSERT INTO child_packages (owner_shop_id) VALUES (1), (1), (2)"))
            conn.execute(text(
                "INSERT INTO reseller_settings (reseller_user_id, key, value) VALUES (2, 'child_sales_on', '1'), (3, 'x', 'y')"
            ))
            with Operations.context(MigrationContext.configure(conn)):
                for step in (migration.upgrade, migration.upgrade, migration.downgrade, migration.downgrade):
                    step()
            rows = conn.execute(text(
                "SELECT reseller_user_id, value FROM reseller_settings WHERE key = 'child_sales_on' ORDER BY 1"
            )).all()
        self.assertEqual(rows, [(1, "0"), (2, "1")])


if __name__ == "__main__":
    unittest.main()
