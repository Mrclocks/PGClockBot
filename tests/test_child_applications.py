"""Asking a representative for sub-representation: who may, what is held, paying, deciding and giving money back once."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, func, inspect, select, text, update

from app.db.models import (
    BotUser,
    ChildPackage,
    Order,
    OrderStatus,
    OrgPrincipal,
    Payment,
    PgAdminSubscription,
    ResellerApplication,
    ResellerPlan,
    ResellerProfile,
    Role,
    Setting,
)
from app.services.child_application_decisions import NOT_FINISHED, NOT_YOURS, approve, reject, settle_applications
from app.services.child_application_holds import held_for_applications
from app.services.child_applications import HAS_SHOP, RENEWAL_UNAVAILABLE, SALES_CLOSED, UNAVAILABLE
from app.services.child_packages import HAS_REQUEST, IS_OFF, PackageValues, delete_package
from app.services.child_sales import NOT_ALLOWED_YET, sales_state, save_sales
from app.services.child_sales_fields import AUTO_KEY, SELL_KEY
from app.services.org_principals import DEPTH_TWO
from app.services.pasarguard import PasarGuardError
from app.services.representative_creation import finish_pending_children
from app.services.representative_plan_fields import CHILD_SALES_KEY
from app.services.resellers import count_waiting_applications, get_application, list_applications
from app.services.shop_closing_rows import waiting_applications
from app.services.stuck_order_resolution import APPLICATION_IN_PROGRESS, cancel_and_refund
from app.services.users import delete_bot_user, set_setting
from tests.child_sales_case import FUNDS, PRICE, SOLD, SalesCase
from tests.postgres_support import scoped_sync_engine

LATE = datetime.now(timezone.utc) - timedelta(hours=1)
REFUSED = PasarGuardError("no", status_code=400)


class AskTests(SalesCase):
    async def test_a_paid_and_approved_request_makes_the_buyer_a_sub_representative(self) -> None:
        app_id = await self.ask(username="ali_shop")
        self.assertEqual((await self.app(app_id)).status, "pending_payment")
        await self.pay(app_id)
        app = await self.app(app_id)
        self.assertEqual((app.status, await self.funds()), ("awaiting_approval", FUNDS - PRICE))
        self.assertEqual(self.to_shop.await_count, 1)
        async with self.Session() as session:
            decision = await approve(session, await self.staff(), app_id)
        self.assertTrue(decision.is_done)
        shop = await self.shop_of()
        self.assertEqual(shop.pg_admin_username, "ali_shop")
        self.assertEqual((self.panel.gb("ali_shop"), self.panel.gb("rep")), (50, 150))
        sub = await self.sub("ali_shop")
        self.assertEqual((sub.child_package_id, sub.period_price), (self.offer, PRICE))
        body = self.to_buyer.await_args.kwargs
        self.assertIn("ali_shop", body["body"])
        self.assertNotIn("رمز:", body["retry_body"])
        self.assertEqual(body["shop_id"], self.parent.shop_id)
        self.assertEqual((await self.app(app_id)).status, "approved")

    async def test_nobody_can_ask_until_the_owner_and_the_representative_both_opened_it(self) -> None:
        for key, shop_id in ((CHILD_SALES_KEY, 0), (SELL_KEY, self.parent.shop_id)):
            async with self.Session() as session:
                await set_setting(session, key, "0", reseller_id=shop_id)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, SALES_CLOSED):
                await self.ask()
            async with self.Session() as session:
                await set_setting(session, key, "1", reseller_id=shop_id)
        self.assertTrue(await self.ask())

    async def test_sales_are_open_until_the_owner_closes_them_and_only_for_packages_with_children(self) -> None:
        async with self.Session() as session:
            await session.execute(delete(Setting).where(Setting.key == CHILD_SALES_KEY))
            await session.commit()
        self.assertTrue(await self.ask())
        await self.put(ResellerPlan, (await self.shop_of(self.parent.shop_id)).plan_id, can_create_children=False)
        await self.put(ResellerProfile, (await self.shop_of(self.parent.shop_id)).id, can_create_children=False)
        with self.assertRaisesRegex(ValueError, SALES_CLOSED):
            await self.ask(await self.customer(777))

    async def test_a_shop_cannot_open_sales_by_itself(self) -> None:
        async with self.Session() as session:
            await set_setting(session, CHILD_SALES_KEY, "0", reseller_id=0)
            await set_setting(session, CHILD_SALES_KEY, "1", reseller_id=self.parent.shop_id)
            await set_setting(session, SELL_KEY, "0", reseller_id=self.parent.shop_id)
            state = await sales_state(session, await self.staff())
            self.assertFalse(state.is_allowed or state.is_open)
            with self.assertRaisesRegex(ValueError, NOT_ALLOWED_YET):
                await save_sales(session, await self.staff(), {SELL_KEY: "1"})

    async def test_the_other_settings_can_be_saved_while_the_owner_keeps_sales_closed(self) -> None:
        async with self.Session() as session:
            await set_setting(session, CHILD_SALES_KEY, "0", reseller_id=0)
            state = await save_sales(session, await self.staff(), {SELL_KEY: "1", AUTO_KEY: "1"})
        self.assertEqual((state.values[AUTO_KEY], state.is_on, state.is_open), ("1", True, False))

    async def test_settings_take_only_their_own_keys_and_values(self) -> None:
        async with self.Session() as session:
            for values in ({"card_number": "1"}, {SELL_KEY: "5"}):
                with self.assertRaises(ValueError):
                    await save_sales(session, await self.staff(), values)
            self.assertFalse((await save_sales(session, await self.staff(), {SELL_KEY: "0"})).is_on)

    async def test_another_shops_package_and_a_package_that_is_off_are_refused(self) -> None:
        foreign = await self.package(SOLD, self.other)
        with self.assertRaisesRegex(ValueError, UNAVAILABLE):
            await self.ask(package_id=foreign)
        await self.put(ChildPackage, self.offer, is_active=False)
        extra = await self.package(SOLD)
        with self.assertRaisesRegex(ValueError, IS_OFF):
            await self.ask()
        self.assertTrue(await self.ask(package_id=extra))

    async def test_a_representative_and_the_shop_itself_cannot_ask(self) -> None:
        for user_id in (self.other.shop_id, self.parent.shop_id):
            with self.assertRaisesRegex(ValueError, HAS_SHOP):
                await self.ask(user_id)

    async def test_two_taps_open_one_request(self) -> None:
        done = await asyncio.gather(self.ask(), self.ask(), return_exceptions=True)
        self.assertEqual(sum(isinstance(item, int) for item in done), 1)

    async def test_requests_to_a_shop_never_reach_the_platforms_lists(self) -> None:
        app_id = await self.ask()
        await self.pay(app_id)
        async with self.Session() as session:
            self.assertIsNone(await get_application(session, app_id))
            self.assertEqual(await list_applications(session), [])
            self.assertEqual(await count_waiting_applications(session), 0)


class HoldTests(SalesCase):
    async def test_two_customers_cannot_ask_for_the_same_volume_at_once(self) -> None:
        big = await self.package(PackageValues(name="بزرگ", gb=120, users=10, duration_days=30, price=PRICE))
        second = await self.customer(502)
        done = await asyncio.gather(self.ask(package_id=big), self.ask(second, big), return_exceptions=True)
        self.assertEqual(sorted(type(item).__name__ for item in done), ["ValueError", "int"])

    async def test_an_unpaid_request_lets_go_after_half_an_hour_and_is_checked_again_before_payment(self) -> None:
        big = await self.package(PackageValues(name="بزرگ", gb=120, users=10, duration_days=30, price=PRICE))
        first, second = await self.ask(package_id=big), await self.customer(502)
        await self.put(ResellerApplication, first, held_until=LATE)
        other = await self.ask(second, big)
        await self.pay(other)
        with self.assertRaisesRegex(ValueError, UNAVAILABLE):
            await self.pay(first)
        self.assertEqual(await self.funds(), FUNDS)

    async def test_a_sent_receipt_holds_until_it_is_decided(self) -> None:
        app_id = await self.ask()
        await self.put(ResellerApplication, app_id, held_until=LATE)
        async with self.Session() as session:
            self.assertEqual((await held_for_applications(session, self.parent.shop_id)).share.gb, 0)
        await self.put(Order, (await self.app(app_id)).order_id, status=OrderStatus.AWAITING_APPROVAL.value)
        async with self.Session() as session:
            held = await held_for_applications(session, self.parent.shop_id)
            self.assertEqual((held.share.gb, held.places), (50, 1))
            self.assertEqual((await held_for_applications(session, self.other.shop_id)).places, 0)

    async def test_open_requests_count_against_the_number_of_sub_representatives(self) -> None:
        async with self.Session() as session:
            plan = await session.scalar(select(ResellerPlan))
            plan.can_create_children, plan.max_children = True, 1
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == self.parent.shop_id).values(plan_id=plan.id))
            await session.commit()
        await self.ask()
        with self.assertRaisesRegex(ValueError, UNAVAILABLE):
            await self.ask(await self.customer(502))

    async def test_a_payment_is_refused_after_the_representative_stopped(self) -> None:
        app_id = await self.ask()
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep").values(expires_at=LATE))
            await session.commit()
        with self.assertRaisesRegex(ValueError, SALES_CLOSED):
            await self.pay(app_id)
        self.assertEqual(await self.funds(), FUNDS)

    async def test_what_was_agreed_stays_when_the_package_changes_after_the_payment(self) -> None:
        app_id = await self.ask(username="agreed")
        await self.pay(app_id)
        await self.put(ChildPackage, self.offer, gb=5, price=1, duration_days=1, is_active=False)
        async with self.Session() as session:
            await approve(session, await self.staff(), app_id)
        self.assertEqual((self.panel.gb("agreed"), (await self.sub("agreed")).period_price), (50, PRICE))

    async def test_a_package_with_an_open_request_is_not_deleted(self) -> None:
        await self.ask()
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, HAS_REQUEST):
                await delete_package(session, await self.staff(), self.offer)


class DecideTests(SalesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.request = await self.ask(username="ali_shop")
        await self.pay(self.request)

    async def test_another_representative_cannot_see_approve_or_reject_it(self) -> None:
        for decide in (approve, reject):
            async with self.Session() as session:
                with self.assertRaisesRegex(ValueError, NOT_YOURS):
                    await decide(session, await self.staff(self.other), self.request)
        self.assertEqual((await self.app(self.request)).status, "awaiting_approval")

    async def test_approving_twice_at_once_makes_one(self) -> None:
        staff = await self.staff()

        async def once():
            async with self.Session() as session:
                return await approve(session, staff, self.request)

        done = await asyncio.gather(once(), once(), return_exceptions=True)
        self.assertEqual(sum(isinstance(item, ValueError) for item in done), 1)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(OrgPrincipal).where(OrgPrincipal.depth == DEPTH_TWO)), 1)

    async def test_rejecting_twice_refunds_once_to_this_shops_wallet(self) -> None:
        staff = await self.staff()

        async def once():
            async with self.Session() as session:
                return await reject(session, staff, self.request)

        done = await asyncio.gather(once(), once(), return_exceptions=True)
        self.assertEqual(sorted(str(type(item).__name__) for item in done), ["ValueError", "int"])
        self.assertEqual(await self.funds(), FUNDS)
        async with self.Session() as session:
            self.assertEqual(int((await session.get(BotUser, self.buyer)).wallet_balance or 0), 0)
        self.assertIsNone(await self.shop_of())

    async def test_approving_and_rejecting_at_once_never_does_both(self) -> None:
        staff = await self.staff()

        async def run(decide):
            async with self.Session() as session:
                return await decide(session, staff, self.request)

        await asyncio.gather(run(approve), run(reject), return_exceptions=True)
        self.assertEqual(await self.shop_of() is None, await self.funds() == FUNDS)

    async def test_a_definite_refusal_leaves_it_to_decide_with_the_reason(self) -> None:
        self.panel.refuse["ali_shop"] = REFUSED
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await approve(session, await self.staff(), self.request)
        app = await self.app(self.request)
        self.assertEqual(app.status, "awaiting_approval")
        self.assertTrue(app.last_error)
        self.assertIsNone(await self.shop_of())
        self.assertEqual(self.panel.gb("rep"), 200)
        async with self.Session() as session:
            buyer = await session.get(BotUser, self.buyer)
            self.assertEqual((buyer.role, buyer.reseller_id), (Role.USER.value, self.parent.shop_id))
            await reject(session, await self.staff(), self.request)
        self.assertEqual(await self.funds(), FUNDS)

    async def test_a_lost_answer_is_neither_refunded_nor_repeated_and_ends_with_one_login(self) -> None:
        make = self.panel.create_admin

        async def made_but_silent(payload):
            await make(payload)
            self.panel.unreadable.add("ali_shop")
            raise PasarGuardError("timeout")

        with patch.object(self.panel, "create_admin", made_but_silent):
            async with self.Session() as session:
                decision = await approve(session, await self.staff(), self.request)
        self.assertFalse(decision.is_done)
        async with self.Session() as session:
            for decide in (approve, reject):
                with self.assertRaises(ValueError):
                    await decide(session, await self.staff(), self.request)
        self.assertEqual(await self.funds(), FUNDS - PRICE)
        await self.put(ResellerApplication, self.request, updated_at=LATE)
        self.assertEqual(await settle_applications(self.Session), 0)
        self.panel.unreadable.clear()
        async with self.Session() as session:
            await session.execute(text("UPDATE org_principal_provisions SET created_at = now() - interval '1 hour'"))
            await session.commit()
        await finish_pending_children(self.Session, self.panel)
        self.assertEqual(await settle_applications(self.Session), 1)
        self.assertEqual(await settle_applications(self.Session), 0)
        self.assertEqual((await self.app(self.request)).status, "approved")
        self.assertEqual(self.to_buyer.await_count, 1)
        self.assertEqual(len([name for name in self.panel.admins if name == "ali_shop"]), 1)

    async def test_a_claim_whose_process_died_before_anything_was_made_is_given_back(self) -> None:
        await self.put(ResellerApplication, self.request, status="provisioning", updated_at=LATE)
        self.assertEqual(await settle_applications(self.Session), 1)
        app = await self.app(self.request)
        self.assertEqual((app.status, app.last_error), ("awaiting_approval", NOT_FINISHED))

    async def test_a_fresh_claim_is_left_alone(self) -> None:
        await self.put(ResellerApplication, self.request, status="provisioning", updated_at=datetime.now(timezone.utc))
        self.assertEqual(await settle_applications(self.Session), 0)

    async def test_the_stuck_order_list_does_not_refund_while_the_outcome_is_unknown(self) -> None:
        order_id = (await self.app(self.request)).order_id
        await self.put(ResellerApplication, self.request, status="provisioning")
        await self.put(Order, order_id, status=OrderStatus.PAID.value, updated_at=LATE, delivered_at=None)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, APPLICATION_IN_PROGRESS):
                await cancel_and_refund(session, await self.staff_of_shop(), order_id, actor="t")
        self.assertEqual(await self.funds(), FUNDS - PRICE)

    async def staff_of_shop(self) -> dict:
        return {**await self.staff(), "role": "reseller"}

    async def test_a_name_taken_meanwhile_is_replaced(self) -> None:
        self.panel.add("ali_shop", gb=1)
        async with self.Session() as session:
            self.assertTrue((await approve(session, await self.staff(), self.request)).is_done)
        self.assertNotEqual((await self.shop_of()).pg_admin_username, "ali_shop")

    async def test_a_buyer_who_got_a_shop_meanwhile_keeps_it_and_gets_the_money_back(self) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=self.buyer, pg_admin_username="own", is_active=True))
            await session.commit()
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await approve(session, await self.staff(), self.request)
            await reject(session, await self.staff(), self.request)
        self.assertEqual((await self.shop_of()).pg_admin_username, "own")
        self.assertEqual(await self.funds(), FUNDS)

    async def test_a_shop_with_a_waiting_request_counts_it_before_closing(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await waiting_applications(session, self.parent.shop_id), 1)
            self.assertEqual(await waiting_applications(session, self.other.shop_id), 0)

    async def test_the_buyers_account_can_still_be_deleted_after_a_rejection(self) -> None:
        async with self.Session() as session:
            await reject(session, await self.staff(), self.request)
            await delete_bot_user(session, self.buyer)
        self.assertIsNone(await self.app(self.request))


class AutomaticTests(SalesCase):
    async def test_a_wallet_payment_creates_at_once_when_the_representative_chose_that(self) -> None:
        await self.automatic()
        app_id = await self.ask(username="ali_shop")
        await self.pay(app_id)
        self.assertEqual((await self.app(app_id)).status, "approved")
        self.assertEqual(self.panel.gb("ali_shop"), 50)
        self.assertEqual(self.to_buyer.await_count, 1)

    async def test_a_receipt_nobody_looked_at_waits_for_the_representative(self) -> None:
        from app.services.resellers import settle_application_order

        await self.automatic()
        app_id = await self.ask()
        async with self.Session() as session:
            order = await session.get(Order, (await self.app(app_id)).order_id)
            order.status = OrderStatus.PAID.value
            payment = Payment(order_id=order.id, user_id=self.buyer, amount=PRICE, status="approved", receipt_at=LATE)
            session.add(payment)
            await session.commit()
            await settle_application_order(session, order)
        self.assertEqual((await self.app(app_id)).status, "awaiting_approval")
        self.assertIsNone(await self.shop_of())

    async def test_a_refused_automatic_creation_keeps_the_payment_for_the_representative(self) -> None:
        await self.automatic()
        app_id = await self.ask(username="ali_shop")
        self.panel.refuse["ali_shop"] = REFUSED
        await self.pay(app_id)
        app = await self.app(app_id)
        self.assertEqual(app.status, "awaiting_approval")
        self.assertTrue(app.last_error)
        self.assertEqual(self.to_shop.await_count, 1)
        self.assertEqual(await self.funds(), FUNDS - PRICE)


class RenewalTests(SalesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.automatic()
        await self.pay(await self.ask(username="ali_shop"))
        self.before = await self.sub("ali_shop")
        self.to_buyer.reset_mock()

    async def test_a_paid_renewal_gives_the_next_period_once(self) -> None:
        self.panel.admins["ali_shop"]["used_traffic"] = 0
        app_id = await self.ask_renewal()
        await self.pay(app_id)
        after = await self.sub("ali_shop")
        self.assertEqual((await self.app(app_id)).status, "approved")
        self.assertEqual(after.renew_generation, self.before.renew_generation + 1)
        self.assertEqual((after.expires_at - self.before.expires_at).days, 30)
        self.assertEqual(await self.funds(), FUNDS - 2 * PRICE)

    async def test_the_shop_is_told_of_a_renewal_only_when_it_did_not_approve_it(self) -> None:
        app_id = await self.ask_renewal()
        self.to_shop.reset_mock()
        await self.put(ResellerApplication, app_id, status="awaiting_approval")
        async with self.Session() as session:
            await approve(session, await self.staff(), app_id, reviewer_tg=0)
        self.assertEqual((self.to_buyer.await_count, self.to_shop.await_count), (1, 0))
        await self.pay(await self.ask_renewal())
        self.assertEqual(self.to_shop.await_count, 1)

    async def test_a_renewal_is_not_sold_when_the_volume_is_not_there(self) -> None:
        self.panel.admins["ali_shop"]["used_traffic"] = 40 * 1024**3
        await self.create(await self.package(PackageValues(name="ب", gb=140, users=5)), "filler")
        with self.assertRaisesRegex(ValueError, RENEWAL_UNAVAILABLE):
            await self.ask_renewal()

    async def test_only_the_shop_above_can_be_paid_for_it(self) -> None:
        from app.services.child_applications import NOT_RENEWABLE, open_renewal

        await self.package(SOLD, self.other)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, NOT_RENEWABLE):
                await open_renewal(session, await session.get(BotUser, self.buyer), self.other.shop_id)

    async def test_a_renewal_the_panel_refuses_can_be_rejected_and_refunded(self) -> None:
        app_id = await self.ask_renewal()
        self.panel.unreadable.add("rep")
        with self.assertRaisesRegex(ValueError, RENEWAL_UNAVAILABLE):
            await self.pay(app_id)
        self.assertEqual(await self.funds(), FUNDS - PRICE)


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0217_child_applications.py"
        spec = importlib.util.spec_from_file_location("migration_0217", path)
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.engine = scoped_sync_engine()
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            for table in ("bot_users", "child_packages"):
                conn.execute(text(f"CREATE TABLE {table} (id integer primary key)"))
            conn.execute(text(
                "CREATE TABLE reseller_applications (id integer primary key, plan_id integer NOT NULL, status varchar(32))"
            ))
            conn.execute(text("INSERT INTO reseller_applications VALUES (1, 5, 'approved')"))
            conn.execute(text("INSERT INTO bot_users VALUES (7)"))

    def _run(self, conn, *steps: str) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            for step in steps:
                getattr(self.migration, step)()

    def test_the_platforms_requests_stay_and_it_runs_twice(self) -> None:
        with self.engine.begin() as conn:
            self._run(conn, "upgrade", "upgrade")
            row = conn.execute(text("SELECT id, plan_id, shop_id, kind, agreed_gb FROM reseller_applications")).all()
            self.assertEqual(row, [(1, 5, None, "new", 0)])
            conn.execute(text("INSERT INTO reseller_applications (id, shop_id, status) VALUES (2, 7, 'rejected')"))
            self._run(conn, "downgrade", "downgrade")
            self.assertEqual(conn.execute(text("SELECT * FROM reseller_applications")).all(), [(1, 5, "approved")])
            self.assertFalse(
                {c["name"]: c for c in inspect(conn).get_columns("reseller_applications")}["plan_id"]["nullable"]
            )

    def test_it_does_not_drop_a_paid_request_somebody_must_still_decide(self) -> None:
        with self.engine.begin() as conn:
            self._run(conn, "upgrade")
            conn.execute(text("INSERT INTO reseller_applications (id, shop_id, status) VALUES (2, 7, 'awaiting_approval')"))
            with self.assertRaises(RuntimeError):
                self._run(conn, "downgrade")
            self.assertEqual(conn.execute(text("SELECT count(*) FROM reseller_applications")).scalar_one(), 2)


if __name__ == "__main__":
    unittest.main()
