"""Moving up in the middle of a period: what it costs, what changes, and that it is paid once."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from sqlalchemy import select, text

from app.bot.handlers import reseller_package as bot
from app.db.models import BotUser, Order, Payment, PgAdminSubscription, ResellerPlan, ResellerProfile, WalletTransaction
from app.services.billing import GB
from app.services.orders import fulfill_paid_order, pay_with_wallet
from app.services.package_offers import WAY_DIFFERENCE, WAY_FRESH, upgrade_offers
from app.services.package_upgrade import PRICE_CHANGED, UPGRADE_CLOSED, upgrade_package
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import get_subscription
from app.services.representative_shares import Share
from app.services.reseller_package import STALE_PAGE, package_overview, renew_package
from app.services.reseller_package_orders import STALE_ORDER, STALE_RETURNED, create_package_order, parse_note, pays_difference
from tests.postgres_support import scoped_sync_engine
from tests.test_package_fit import BIG, CURRENT, MoveCase

NOW = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


def package(number: int, *, gb: int, users: int, price: int, renew: int = 0, days: int = 30, **extra) -> ResellerPlan:
    return ResellerPlan(
        id=number, name=f"p{number}", included_gb=gb, included_users=users, price=price, renew_price=renew,
        duration_days=days, plan_kind="subscription", billing_mode="fixed", keep_extra_gb_on_renew=True,
        keep_extra_users_on_renew=True, renew_pricing_mode="fixed", **{"charge_entry_on_upgrade": False, **extra},
    )


class OfferTests(unittest.TestCase):
    def setUp(self) -> None:
        self.small = package(1, gb=100, users=10, price=300, renew=300)
        self.large = package(2, gb=200, users=20, price=900, renew=600)

    def sub(self, *, days: float = 10, **changes) -> PgAdminSubscription:
        fields = {
            "pg_username": "rep", "plan_id": 1, "access_status": "active", "expires_at": NOW + timedelta(days=days),
            "base_gb": 100, "base_users": 10, "period_price": 300, "period_paid": 300, **changes,
        }
        return PgAdminSubscription(**fields)

    def amounts(self, sub: PgAdminSubscription, *, unused: int | None = 100, target: ResellerPlan | None = None) -> dict[str, int]:
        offers = upgrade_offers(self.small, target or self.large, sub, NOW, unused_percent=unused)
        return {offer.way: offer.amount for offer in offers}

    def test_the_difference_does_not_shrink_with_time_inside_one_period(self) -> None:
        for days in (30, 10, 0.5):
            self.assertEqual(self.amounts(self.sub(days=days))[WAY_DIFFERENCE], 300)

    def test_time_bought_ahead_is_paid_for_too(self) -> None:
        # 45 days of a 30-day package: one and a half periods get the larger capacity.
        self.assertEqual(self.amounts(self.sub(days=45)), {WAY_DIFFERENCE: 450})
        self.assertEqual(self.amounts(self.sub(days=30.01))[WAY_DIFFERENCE], 310, "a started day counts whole")

    def test_a_raised_price_of_the_current_package_is_not_a_discount(self) -> None:
        self.small.renew_price = 500
        self.assertEqual(self.amounts(self.sub())[WAY_DIFFERENCE], 300)
        self.small.renew_price = 200
        self.assertEqual(self.amounts(self.sub())[WAY_DIFFERENCE], 400)

    def test_the_entry_difference_is_charged_once_and_only_when_asked(self) -> None:
        self.large.charge_entry_on_upgrade = True
        self.assertEqual(self.amounts(self.sub(days=45))[WAY_DIFFERENCE], 450 + 300)
        self.assertEqual(self.amounts(self.sub(days=30))[WAY_FRESH], 600 + 300 - 300)

    def test_a_fresh_period_credits_the_smaller_of_time_and_volume_left(self) -> None:
        self.assertEqual(self.amounts(self.sub(days=15), unused=80)[WAY_FRESH], 600 - 150)
        self.assertEqual(self.amounts(self.sub(days=15), unused=20)[WAY_FRESH], 600 - 60)
        self.assertEqual(self.amounts(self.sub(days=15, period_paid=100))[WAY_FRESH], 600 - 50, "never more than was paid")

    def test_no_credit_without_a_recorded_payment_or_a_known_usage(self) -> None:
        for sub, unused in ((self.sub(period_paid=0), 100), (self.sub(period_paid=None), 100), (self.sub(), None)):
            self.assertEqual(self.amounts(sub, unused=unused), {WAY_DIFFERENCE: 300})

    def test_an_ended_period_or_another_length_has_no_difference(self) -> None:
        self.assertEqual(self.amounts(self.sub(days=0)), {})
        self.assertEqual(self.amounts(self.sub(access_status="expired")), {})
        self.assertEqual(self.amounts(self.sub(plan_id=9)), {})
        quarter = package(3, gb=600, users=60, price=1500, days=90)
        self.assertEqual(self.amounts(self.sub(), target=quarter), {WAY_FRESH: 1400})

    def test_a_larger_package_that_is_not_dearer_is_left_to_the_owner(self) -> None:
        self.large.renew_price = 300
        self.assertEqual(self.amounts(self.sub()), {})

    def test_packages_without_time_pay_the_plain_difference(self) -> None:
        self.small.duration_days = self.large.duration_days = 0
        self.assertEqual(self.amounts(self.sub(expires_at=None)), {WAY_DIFFERENCE: 300})


class UpgradeCase(MoveCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ends = datetime.now(timezone.utc) + timedelta(days=20, hours=1)
        async with self.Session() as session:
            (await session.get(ResellerPlan, BIG)).price = 400
            sub = await get_subscription(session, "rep")
            sub.expires_at, sub.period_price, sub.period_paid = self.ends, 100, 100
            await session.commit()
        notify = patch("app.services.reseller_purchase_notify.notify_package_wallet_renew", AsyncMock())
        notify.start()
        self.addCleanup(notify.stop)
        self.panel.admins["rep"]["used_traffic"] = 20 * GB

    async def upgrade(self, way: str = WAY_DIFFERENCE, *, generation: int = 0, agreed: int | None = None) -> dict:
        async with self.Session() as session:
            return await upgrade_package(
                session, owner=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=BIG, generation=generation,
                way=way, agreed_amount=agreed,
            )

    async def sub(self) -> PgAdminSubscription:
        async with self.Session() as session:
            return await get_subscription(session, "rep")

    async def plan_of_shop(self) -> int:
        async with self.Session() as session:
            return int((await session.get(ResellerProfile, self.parent.profile_id)).plan_id)

    async def untouched(self) -> None:
        sub = await self.sub()
        self.assertEqual((await self.wallet(), await self.total("rep"), await self.plan_of_shop()), (1000, Share(200, 100), CURRENT))
        self.assertEqual((sub.plan_id, sub.expires_at, sub.period_price, sub.period_paid), (CURRENT, self.ends, 100, 100))


class DifferenceTests(UpgradeCase):
    async def test_only_the_capacity_and_the_package_change(self) -> None:
        await self.set_share(50, 20)
        result = await self.upgrade()
        sub = await self.sub()
        self.assertEqual((result["amount"], await self.wallet(), await self.plan_of_shop()), (300, 700, BIG))
        self.assertEqual((sub.expires_at, sub.period_price, sub.period_paid), (self.ends, 400, 400))
        self.assertEqual((await self.total("rep"), await self.total("sub")), (Share(600, 300), Share(50, 20)))
        self.assertEqual((self.panel.gb("rep"), self.panel.users("rep"), self.panel.gb("sub")), (550, 280, 50))
        self.assertEqual(self.panel.admins["rep"]["used_traffic"], 20 * GB)
        self.assertTrue(result["has_children"])

    async def test_a_repeated_press_pays_once(self) -> None:
        await self.upgrade()
        with self.assertRaisesRegex(ValueError, UPGRADE_CLOSED):
            await self.upgrade()
        self.assertEqual(await self.wallet(), 700)

    async def test_an_old_page_or_a_changed_price_charges_nothing(self) -> None:
        with self.assertRaisesRegex(ValueError, STALE_PAGE[:20]):
            await self.upgrade(generation=3)
        with self.assertRaisesRegex(ValueError, PRICE_CHANGED[:20]):
            await self.upgrade(agreed=299)
        await self.untouched()

    async def test_a_refusal_of_the_panel_returns_everything(self) -> None:
        self.panel.refuse["rep"] = PasarGuardError("no", 422)
        with self.assertRaises(ValueError):
            await self.upgrade()
        await self.untouched()

    async def test_a_lost_answer_keeps_the_upgrade_and_warns(self) -> None:
        self.panel.lose_answer["rep"] = PasarGuardError("timeout")
        result = await self.upgrade()
        self.assertTrue(result["warnings"])
        self.assertEqual((await self.wallet(), await self.total("rep")), (700, Share(600, 300)))
        self.assertEqual(self.panel.gb("rep"), 600)

    async def test_a_poor_wallet_or_a_full_owner_account_changes_nothing(self) -> None:
        self.panel.admins["root"]["data_limit"] = 500 * GB
        with self.assertRaisesRegex(ValueError, "ادمین اصلی"):
            await self.upgrade()
        await self.untouched()
        self.panel.admins["root"]["data_limit"] = 0
        async with self.Session() as session:
            (await session.get(BotUser, self.parent.shop_id)).wallet_balance = 299
            await session.commit()
        with self.assertRaises(ValueError):
            await self.upgrade()
        self.assertEqual((await self.wallet(), await self.total("rep")), (299, Share(200, 100)))

    async def test_bought_extras_stay_without_a_charge(self) -> None:
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            sub.extra_gb_purchased = 30
            await session.commit()
        self.panel.admins["rep"]["data_limit"] = 230 * GB
        self.assertEqual((await self.upgrade())["amount"], 300)
        self.assertEqual((await self.total("rep")).gb, 630)

    async def test_a_sub_representative_cannot_buy_a_package(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await upgrade_package(
                    session, owner=await session.get(BotUser, self.child.shop_id),
                    profile=await session.get(ResellerProfile, self.child.profile_id), plan_id=BIG, generation=0,
                    way=WAY_DIFFERENCE,
                )
        await self.untouched()


class FreshPeriodTests(UpgradeCase):
    async def test_the_old_period_is_credited_and_nothing_is_carried(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerPlan, BIG)).carry_unused_volume = True
            await session.commit()
        result = await self.upgrade(WAY_FRESH)
        # 20 of 30 days and 90% of the volume are left; the time is less.
        self.assertEqual((result["amount"], await self.wallet()), (400 - 66, 1000 - 334))
        sub = await self.sub()
        self.assertLess(abs(sub.expires_at - datetime.now(timezone.utc) - timedelta(days=30)), timedelta(minutes=1))
        self.assertEqual((sub.carried_gb, sub.period_price, sub.period_paid), (0, 400, 400))
        self.assertEqual(self.panel.admins["rep"]["used_traffic"], 0)

    async def test_what_customers_and_sub_representatives_took_is_not_credited(self) -> None:
        await self.set_share(80, 20)
        self.panel.admins["sub"]["used_traffic"] = 60 * GB
        await self.sell(self.parent, 40)
        # 200 GB: 20 used, 40 sold, 60 used by the child; 40% is left.
        self.assertEqual((await self.upgrade(WAY_FRESH))["amount"], 400 - 40)

    async def test_a_silent_panel_gives_no_credit_and_takes_no_money(self) -> None:
        self.panel.unreadable.add("rep")
        with self.assertRaises(ValueError):
            await self.upgrade(WAY_FRESH)
        await self.untouched()


class OrderTests(UpgradeCase):
    async def order(self) -> int:
        async with self.Session() as session:
            order = await create_package_order(
                session, owner=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=BIG, generation=0, difference=True,
            )
            self.assertEqual((order.amount, parse_note(order.note), pays_difference(order.note)), (300, (BIG, 0), True))
            return int(order.id)

    async def pay_by_card(self, order_id: int) -> Order:
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            order.status, order.payment_method = "paid", "card"
            session.add(Payment(order_id=order_id, user_id=order.user_id, amount=order.amount, method="card", status="approved"))
            await session.commit()
            with patch("app.services.stuck_order_resolution.notify_payer", AsyncMock()):
                return await fulfill_paid_order(session, order)

    async def renew(self) -> None:
        async with self.Session() as session:
            await renew_package(
                session, owner=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=CURRENT, generation=0,
            )

    async def status(self, order_id: int) -> str:
        async with self.Session() as session:
            return str((await session.get(Order, order_id)).status)

    async def test_a_paid_invoice_keeps_its_price_and_leaves_the_wallet(self) -> None:
        order_id = await self.order()
        async with self.Session() as session:
            (await session.get(ResellerPlan, BIG)).price = 900
            await session.commit()
        self.assertEqual((await self.pay_by_card(order_id)).status, "delivered")
        sub = await self.sub()
        self.assertEqual((await self.wallet(), sub.expires_at, sub.base_gb, sub.period_paid), (1000, self.ends, 600, 400))

    async def test_an_invoice_overtaken_by_a_renewal_goes_to_the_wallet_once(self) -> None:
        order_id = await self.order()
        await self.renew()
        with self.assertRaisesRegex(ValueError, STALE_RETURNED[:20]):
            await self.pay_by_card(order_id)
        self.assertEqual((await self.wallet(), await self.status(order_id)), (1000 - 100 + 300, "cancelled"))
        self.assertEqual((await self.total("rep")).gb, 200)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await fulfill_paid_order(session, await session.get(Order, order_id))
            credits = (await session.scalars(select(WalletTransaction.amount).where(WalletTransaction.amount > 0))).all()
        self.assertEqual(credits, [300])

    async def test_an_overtaken_invoice_takes_nothing_from_the_wallet(self) -> None:
        order_id = await self.order()
        await self.renew()
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, STALE_ORDER[:20]):
                await pay_with_wallet(
                    session, await session.get(Order, order_id), await session.get(BotUser, self.parent.shop_id)
                )
        self.assertEqual((await self.wallet(), await self.status(order_id)), (900, "pending"))

    async def test_an_invoice_paid_after_the_period_ended_goes_to_the_wallet(self) -> None:
        order_id = await self.order()
        async with self.Session() as session:
            (await get_subscription(session, "rep")).expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await session.commit()
        with self.assertRaisesRegex(ValueError, STALE_RETURNED[:20]):
            await self.pay_by_card(order_id)
        self.assertEqual(await self.wallet(), 1300)


class ScreenTests(UpgradeCase):
    async def test_the_list_offers_both_ways_with_the_price_that_is_charged(self) -> None:
        async with self.Session() as session:
            overview = await package_overview(session, await session.get(ResellerProfile, self.parent.profile_id))
        choice = next(one for one in overview.choices if one.plan.id == BIG)
        self.assertEqual({offer.way: offer.amount for offer in choice.offers}, {WAY_DIFFERENCE: 300, WAY_FRESH: 334})
        _text, markup = bot._upgrade_view(choice, 0, is_reseller_bot=False)
        data = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertEqual(data[:3], [f"res:pkg:u:d:{BIG}:0:300", f"res:pkg:od:{BIG}:0", f"res:pkg:u:f:{BIG}:0:334"])
        _text, markup = bot._upgrade_view(choice, 0, is_reseller_bot=True)
        self.assertFalse([b for row in markup.inline_keyboard for b in row if b.callback_data.startswith("res:pkg:od:")])

    def test_forged_buttons_are_not_read(self) -> None:
        self.assertEqual(bot._parse_upgrade("res:pkg:u:d:3:0:300"), (WAY_DIFFERENCE, 3, 0, 300))
        for data in ("res:pkg:u:x:3:0:300", "res:pkg:u:d:3:0", "res:pkg:u:d:3:0:0", "res:pkg:u:d:3:0:-5", "res:pkg:u:d:a:0:3",
                     f"res:pkg:u:d:3:0:{2**31}", "res:pkg:u:"):
            self.assertIsNone(bot._parse_upgrade(data), data)
        self.assertLessEqual(len(f"res:pkg:u:d:{2**31}:{2**31}:{2**31}"), 64)


class MigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_keeps_rows_and_downgrades(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("upgrades", ROOT / "alembic/versions/0209_package_upgrades.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE reseller_plans (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE pg_admin_subscriptions (id INTEGER PRIMARY KEY, base_gb INTEGER)"))
            conn.execute(text("INSERT INTO reseller_plans VALUES (1)"))
            conn.execute(text("INSERT INTO pg_admin_subscriptions VALUES (1, 100)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertIs(conn.scalar(text("SELECT charge_entry_on_upgrade FROM reseller_plans")), False)
                self.assertEqual(
                    conn.execute(text("SELECT base_gb, period_price, period_paid FROM pg_admin_subscriptions")).one(), (100, None, None)
                )
                migration.downgrade()
                migration.downgrade()
                self.assertEqual({c["name"] for c in sa.inspect(conn).get_columns("pg_admin_subscriptions")}, {"id", "base_gb"})
                self.assertEqual(conn.scalar(text("SELECT base_gb FROM pg_admin_subscriptions")), 100)


if __name__ == "__main__":
    unittest.main()
