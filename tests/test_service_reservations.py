"""Service reservation: paid once when reserved, applied once when the service runs out, refunded once otherwise."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    CustomerNotice,
    Order,
    Payment,
    Plan,
    PlanCategory,
    ServiceAutomation,
    ServiceReservation,
    UserService,
    WalletTransaction,
)
from app.services.service_automation import configure_automation
from app.services.service_reservation_guard import AUTOMATION_BLOCKED
from app.services.service_reservation_runner import process_reservation
from app.services.service_reservations import (
    ALREADY_RESERVED,
    AUTOMATION_ON,
    NEVER_ENDS,
    NOT_OFFERED,
    NOTHING_IN_CATEGORY,
    NOTHING_TO_RESERVE,
    OTHER_CATEGORY_UNSUPPORTED,
    SERVICE_ENDED,
    cancel_reservation,
    create_reservation,
    reservation_screen,
    staff_cancel_reservation,
)
from app.services.finance_tabs import can_manage_reservations, reservation_scope
from app.services.renewal_category import OWN_CATEGORY_ONLY
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

GB = 1024**3
DAY = 86400
ROOT = Path(__file__).resolve().parents[1]
ON = {"service_reservation_enabled": "1"}


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


class FakePG:
    """The panel user of the service: active with time and volume left until a test runs it out."""

    def __init__(self):
        self.info = {"id": 101, "status": "active", "expire": _now() + 5 * DAY, "data_limit": 10 * GB, "used_traffic": 2 * GB}
        self.writes: list[dict] = []
        self.fail_write = False
        self.template = {"group_ids": [9]}

    async def get_user_by_id(self, user_id, **_kwargs):
        return dict(self.info)

    async def modify_user_by_id(self, user_id, payload):
        self.writes.append(dict(payload))
        if self.fail_write:
            raise TimeoutError("response lost")
        self.info.update(payload)
        return dict(self.info)

    async def get_user_template(self, template_id):
        return dict(self.template)

    def run_out(self):
        self.info.update(expire=_now() - 60)


class ReservationTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.pg = FakePG()
        self.bot = AsyncMock()
        self.patches = [
            patch("app.services.service_reservations.get_pg", return_value=self.pg),
            patch("app.services.service_reservations.get_pg_for_reseller", new=AsyncMock(return_value=self.pg)),
            patch("app.services.orders.get_pg", return_value=self.pg),
            patch("app.services.pasarguard.get_pg", return_value=self.pg),
            patch("app.services.pasarguard.get_pg_for_reseller", new=AsyncMock(return_value=self.pg)),
            patch("app.services.orders.assert_provision_renew", new=AsyncMock()),
            patch("app.services.loyalty.consume_loyalty_discount_for_order", new=AsyncMock()),
            patch("app.services.loyalty.on_order_delivered", new=AsyncMock()),
            patch("app.services.notifications.notify_approved_delivery_stuck", new=AsyncMock()),
            patch("app.services.service_reservation_runner.get_all_settings", new=AsyncMock(return_value=dict(ON))),
            patch("app.services.service_automation.get_all_settings", new=AsyncMock(return_value={"pay_wallet_enabled": "1"})),
        ]
        for p in self.patches:
            p.start()
        self.context_token = set_shop_reseller_id(None)
        async with self.Session() as session:
            first = PlanCategory(name="حجمی", audience="users")
            second = PlanCategory(name="نامحدود", audience="users")
            user = BotUser(telegram_id=100, referral_code="RSV100", wallet_balance=1000)
            other_user = BotUser(telegram_id=200, referral_code="RSV200", wallet_balance=1000)
            session.add_all([first, second, user, other_user])
            await session.flush()
            current = Plan(name="monthly", price=200, duration_days=30, data_limit_gb=10, pg_group_ids="1", category_id=first.id)
            bigger = Plan(name="bigger", price=300, duration_days=30, data_limit_gb=20, pg_group_ids="1", category_id=first.id)
            foreign = Plan(name="unlimited", price=400, duration_days=30, data_limit_gb=50, pg_group_ids="5,6", category_id=second.id)
            session.add_all([current, bigger, foreign])
            await session.flush()
            service = UserService(bot_user_id=user.id, plan_id=current.id, pg_user_id=101, pg_username="rsv-user")
            session.add(service)
            await session.commit()
            self.user_id, self.other_user_id, self.service_id = user.id, other_user.id, service.id
            self.current_id, self.bigger_id, self.foreign_id = current.id, bigger.id, foreign.id
            self.foreign_category_id = second.id

    async def asyncTearDown(self):
        reset_shop_reseller_id(self.context_token)
        for p in reversed(self.patches):
            p.stop()
        await self.engine.dispose()

    async def reserve(self, plan_id=None, *, user_id=None, ui=None, price=None):
        async with self.Session() as session:
            user = await session.get(BotUser, user_id or self.user_id)
            return await create_reservation(
                session, user, self.service_id, plan_id or self.bigger_id, ui=dict(ui or ON), expected_price=price
            )

    async def tick(self, reservation_id):
        async with self.Session() as session:
            await process_reservation(session, reservation_id, self.bot)

    async def state(self):
        async with self.Session() as session:
            user = await session.get(BotUser, self.user_id)
            rows = list(await session.scalars(select(ServiceReservation).order_by(ServiceReservation.id)))
            orders = list(await session.scalars(select(Order)))
            ledger = list(await session.scalars(select(WalletTransaction).order_by(WalletTransaction.id)))
            notices = [n.action for n in await session.scalars(select(CustomerNotice).order_by(CustomerNotice.id))]
            return user, rows, orders, ledger, notices


class ReserveTests(ReservationTestCase):
    async def test_reserving_pays_once_and_freezes_the_terms(self):
        row = await self.reserve()
        user, rows, orders, ledger, notices = await self.state()
        self.assertEqual(user.wallet_balance, 700)
        self.assertEqual([r.status for r in rows], ["reserved"])
        self.assertEqual(orders, [])
        self.assertEqual([t.amount for t in ledger], [-300])
        self.assertEqual(notices, ["reservation_reserved"])
        terms = json.loads(row.terms)
        self.assertEqual((terms["volume_bytes"], terms["duration_seconds"]), (20 * GB, 30 * DAY))
        self.assertNotIn("group_ids", terms)
        self.assertFalse(row.other_category)

    async def test_a_second_reservation_is_refused_without_a_second_debit(self):
        await self.reserve()
        with self.assertRaisesRegex(ValueError, ALREADY_RESERVED):
            await self.reserve(self.current_id)
        user, rows, *_ = await self.state()
        self.assertEqual((user.wallet_balance, len(rows)), (700, 1))

    async def test_concurrent_reservations_debit_once(self):
        results = await asyncio.gather(self.reserve(), self.reserve(), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ServiceReservation) for r in results), 1)
        user, rows, _orders, ledger, _ = await self.state()
        self.assertEqual((user.wallet_balance, len(rows), len(ledger)), (700, 1, 1))

    async def test_short_wallet_reserves_nothing(self):
        async with self.Session() as session:
            (await session.get(BotUser, self.user_id)).wallet_balance = 100
            await session.commit()
        with self.assertRaisesRegex(ValueError, "موجودی کافی نیست"):
            await self.reserve()
        user, rows, _o, ledger, notices = await self.state()
        self.assertEqual((user.wallet_balance, rows, ledger, notices), (100, [], [], []))

    async def test_a_changed_price_is_refused(self):
        with self.assertRaisesRegex(ValueError, "قیمت تغییر کرده"):
            await self.reserve(price=250)
        self.assertEqual((await self.state())[0].wallet_balance, 1000)

    async def test_switched_off_shop_offers_nothing(self):
        with self.assertRaisesRegex(ValueError, NOT_OFFERED):
            await self.reserve(ui={"service_reservation_enabled": "0"})

    async def test_plan_outside_the_chosen_plans_is_refused(self):
        with self.assertRaisesRegex(ValueError, "در دسترس نیست"):
            await self.reserve(ui={**ON, "service_reservation_plans": str(self.current_id)})

    async def test_a_service_already_run_out_is_sent_to_renewal(self):
        self.pg.run_out()
        with self.assertRaisesRegex(ValueError, SERVICE_ENDED):
            await self.reserve()

    async def test_a_service_that_never_ends_is_refused(self):
        self.pg.info.update(expire=0, data_limit=0)
        with self.assertRaisesRegex(ValueError, NEVER_ENDS):
            await self.reserve()

    async def test_another_customers_service_cannot_be_reserved(self):
        with self.assertRaisesRegex(ValueError, "سرویس یافت نشد"):
            await self.reserve(user_id=self.other_user_id)

    async def test_another_shops_bot_cannot_reserve(self):
        token = set_shop_reseller_id(999)
        try:
            with self.assertRaisesRegex(ValueError, "فروشگاه خودش"):
                await self.reserve()
        finally:
            reset_shop_reseller_id(token)


class AutomationExclusionTests(ReservationTestCase):
    async def test_reservation_is_refused_while_automatic_renewal_is_on(self):
        async with self.Session() as session:
            user = await session.get(BotUser, self.user_id)
            await configure_automation(session, user, self.service_id, "renew", enabled=True, choice_id=self.current_id)
        with self.assertRaisesRegex(ValueError, AUTOMATION_ON):
            await self.reserve()
        async with self.Session() as session:
            screen = await reservation_screen(session, await session.get(BotUser, self.user_id), self.service_id, ui=dict(ON))
        self.assertEqual((screen.blocked_reason, screen.choices), (AUTOMATION_ON, []))
        self.assertEqual((await self.state())[0].wallet_balance, 1000)

    async def test_reservation_is_allowed_while_the_shop_has_automatic_renewal_paused(self):
        async with self.Session() as session:
            user = await session.get(BotUser, self.user_id)
            await configure_automation(session, user, self.service_id, "renew", enabled=True, choice_id=self.current_id)
        paused = {"pay_wallet_enabled": "1", "auto_renew_enabled": "0"}
        with patch("app.services.service_automation.get_all_settings", new=AsyncMock(return_value=paused)):
            async with self.Session() as session:
                user = await session.get(BotUser, self.user_id)
                screen = await reservation_screen(session, user, self.service_id, ui={**ON, **paused})
            self.assertIsNone(screen.blocked_reason)
            await self.reserve()
        self.assertEqual((await self.state())[0].wallet_balance, 700)

    async def test_automatic_renewal_is_refused_while_a_reservation_is_open(self):
        await self.reserve()
        async with self.Session() as session:
            user = await session.get(BotUser, self.user_id)
            with self.assertRaisesRegex(ValueError, AUTOMATION_BLOCKED):
                await configure_automation(session, user, self.service_id, "renew", enabled=True, choice_id=self.current_id)
            row = await session.get(ServiceAutomation, self.service_id, populate_existing=True)
            self.assertFalse(row.renew_enabled)


class OtherCategoryTests(ReservationTestCase):
    async def test_other_category_is_refused_when_the_shop_keeps_categories(self):
        with self.assertRaisesRegex(ValueError, OWN_CATEGORY_ONLY):
            await self.reserve(self.foreign_id, ui={**ON, "service_reservation_other_category": "0"})

    async def test_an_empty_list_tells_the_customer_why(self):
        async def reason(ui):
            async with self.Session() as session:
                screen = await reservation_screen(session, await session.get(BotUser, self.user_id), self.service_id, ui={**ON, **ui})
                self.assertEqual(bool(screen.choices), not screen.empty_reason)
                return screen.empty_reason

        self.assertEqual(await reason({}), "")
        async with self.Session() as session:
            for plan_id in (self.current_id, self.bigger_id):
                (await session.get(Plan, plan_id)).is_active = False
            await session.commit()
        self.assertEqual(await reason({"service_reservation_other_category": "0"}), NOTHING_IN_CATEGORY)
        async with self.Session() as session:
            (await session.get(Plan, self.foreign_id)).is_active = False
            await session.commit()
        self.assertEqual(await reason({"service_reservation_other_category": "0"}), NOTHING_TO_RESERVE)

    async def test_other_category_freezes_its_groups_and_carries_nothing(self):
        row = await self.reserve(self.foreign_id)
        terms = json.loads(row.terms)
        self.assertTrue(row.other_category)
        self.assertEqual(terms["group_ids"], [5, 6])
        self.assertEqual((terms["carry_volume"], terms["carry_time"]), (False, False))

    async def test_template_plan_takes_the_templates_groups(self):
        async with self.Session() as session:
            plan = await session.get(Plan, self.foreign_id)
            plan.pg_template_id, plan.pg_group_ids = 3, None
            await session.commit()
        row = await self.reserve(self.foreign_id)
        self.assertEqual(json.loads(row.terms)["group_ids"], [9])

    async def test_plan_whose_groups_the_panel_picks_cannot_switch_category(self):
        async with self.Session() as session:
            plan = await session.get(Plan, self.foreign_id)
            plan.pg_group_ids, plan.pg_panel_groups = None, True
            await session.commit()
        with self.assertRaisesRegex(ValueError, OTHER_CATEGORY_UNSUPPORTED):
            await self.reserve(self.foreign_id)
        self.assertEqual((await self.state())[0].wallet_balance, 1000)


class CancelTests(ReservationTestCase):
    async def test_customer_cancel_refunds_once(self):
        await self.reserve()
        async with self.Session() as session:
            await cancel_reservation(session, await session.get(BotUser, self.user_id), self.service_id)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, "رزرو فعالی"):
                await cancel_reservation(session, await session.get(BotUser, self.user_id), self.service_id)
        user, rows, _o, ledger, _n = await self.state()
        self.assertEqual(user.wallet_balance, 1000)
        self.assertEqual([t.amount for t in ledger], [-300, 300])
        self.assertEqual((rows[0].status, rows[0].closed_reason), ("cancelled", "customer"))

    async def test_another_customer_cannot_cancel(self):
        await self.reserve()
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, "سرویس یافت نشد"):
                await cancel_reservation(session, await session.get(BotUser, self.other_user_id), self.service_id)
        self.assertEqual((await self.state())[1][0].status, "reserved")

    async def test_staff_of_another_shop_cannot_refund(self):
        row = await self.reserve()
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, "یافت نشد"):
                await staff_cancel_reservation(session, row.id, shop_id=55)
        async with self.Session() as session:
            await staff_cancel_reservation(session, row.id, shop_id=None)
        user, rows, _o, _l, notices = await self.state()
        self.assertEqual((user.wallet_balance, rows[0].status), (1000, "cancelled"))
        self.assertEqual(notices[-1], "reservation_refunded")


class ActivationTests(ReservationTestCase):
    async def test_nothing_happens_before_the_service_runs_out(self):
        row = await self.reserve()
        await self.tick(row.id)
        _u, rows, orders, *_ = await self.state()
        self.assertEqual((rows[0].status, orders, self.pg.writes), ("reserved", [], []))

    async def test_run_out_service_gets_the_plan_once_without_a_second_debit(self):
        row = await self.reserve()
        self.pg.run_out()
        await self.tick(row.id)
        await self.tick(row.id)
        user, rows, orders, ledger, notices = await self.state()
        self.assertEqual((rows[0].status, len(orders), orders[0].status), ("done", 1, "delivered"))
        self.assertEqual((orders[0].amount, orders[0].plan_id, orders[0].note), (300, self.bigger_id, f"renew:{self.service_id}:auto"))
        self.assertEqual((user.wallet_balance, len(ledger)), (700, 1))
        self.assertEqual(len(self.pg.writes), 1)
        self.assertEqual(notices.count("reservation_done"), 1)
        async with self.Session() as session:
            payments = list(await session.scalars(select(Payment)))
            service = await session.get(UserService, self.service_id)
        self.assertEqual([(p.amount, p.method, p.status) for p in payments], [(300, "wallet", "approved")])
        self.assertEqual(service.plan_id, self.bigger_id)

    async def test_concurrent_passes_apply_once(self):
        row = await self.reserve()
        self.pg.run_out()
        await asyncio.gather(self.tick(row.id), self.tick(row.id))
        _u, rows, orders, *_ = await self.state()
        self.assertEqual((len(orders), len(self.pg.writes)), (1, 1))

    async def test_other_category_moves_groups_and_starts_afresh(self):
        row = await self.reserve(self.foreign_id)
        self.pg.info.update(used_traffic=10 * GB)
        await self.tick(row.id)
        write = self.pg.writes[0]
        self.assertEqual(write["group_ids"], [5, 6])
        self.assertEqual(write["data_limit"], 10 * GB + 50 * GB)
        self.assertLessEqual(abs(write["expire"] - (_now() + 30 * DAY)), 5)
        self.assertEqual((await self.state())[1][0].status, "done")

    async def test_lost_panel_answer_hands_the_order_to_recovery_and_never_buys_again(self):
        row = await self.reserve()
        self.pg.run_out()
        self.pg.fail_write = True
        await self.tick(row.id)
        await self.tick(row.id)
        user, rows, orders, ledger, _n = await self.state()
        self.assertEqual((rows[0].status, len(orders), orders[0].status), ("activating", 1, "paid"))
        self.assertEqual((user.wallet_balance, len(ledger)), (700, 1))
        async with self.Session() as session:
            failures = (await session.execute(text("SELECT count(*) FROM delivery_failures"))).scalar()
        self.assertEqual(failures, 1)

    async def test_order_closed_by_recovery_marks_the_reservation_failed(self):
        row = await self.reserve()
        self.pg.run_out()
        self.pg.fail_write = True
        await self.tick(row.id)
        async with self.Session() as session:
            await session.execute(text("UPDATE orders SET status = 'cancelled'"))
            await session.commit()
        await self.tick(row.id)
        self.assertEqual((await self.state())[1][0].status, "failed")

    async def test_a_transferred_service_refunds_the_payer(self):
        row = await self.reserve()
        async with self.Session() as session:
            (await session.get(UserService, self.service_id)).bot_user_id = self.other_user_id
            await session.commit()
        self.pg.run_out()
        await self.tick(row.id)
        await self.tick(row.id)
        user, rows, orders, ledger, notices = await self.state()
        self.assertEqual((user.wallet_balance, rows[0].status, rows[0].closed_reason), (1000, "cancelled", "owner_changed"))
        self.assertEqual((orders, [t.amount for t in ledger]), ([], [-300, 300]))
        self.assertEqual(notices[-1], "reservation_refunded")
        async with self.Session() as session:
            self.assertEqual((await session.get(BotUser, self.other_user_id)).wallet_balance, 1000)

    async def test_a_cancelled_service_refunds_the_payer(self):
        row = await self.reserve()
        async with self.Session() as session:
            (await session.get(UserService, self.service_id)).is_cancelled = True
            await session.commit()
        await self.tick(row.id)
        user, rows, *_ = await self.state()
        self.assertEqual((user.wallet_balance, rows[0].closed_reason), (1000, "service_gone"))

    async def test_a_deleted_service_refunds_the_payer(self):
        row = await self.reserve()
        async with self.Session() as session:
            await session.execute(text("DELETE FROM service_automations"))
            await session.execute(text("DELETE FROM customer_notices"))
            await session.delete(await session.get(UserService, self.service_id))
            await session.commit()
        await self.tick(row.id)
        user, rows, *_ = await self.state()
        self.assertEqual((user.wallet_balance, rows[0].service_id, rows[0].status), (1000, None, "cancelled"))

    async def test_reminder_is_sent_once_per_period(self):
        row = await self.reserve()
        self.pg.info.update(expire=_now() + 3600)
        await self.tick(row.id)
        await self.tick(row.id)
        notices = (await self.state())[4]
        self.assertEqual(notices.count("reservation_reminder"), 1)

    async def test_ahead_window_applies_only_terms_that_lose_nothing(self):
        row = await self.reserve()
        self.pg.info.update(expire=_now() + 3600)
        with patch(
            "app.services.service_reservation_runner.get_all_settings",
            new=AsyncMock(return_value={**ON, "service_reservation_ahead_hours": "2"}),
        ):
            await self.tick(row.id)
        self.assertEqual((await self.state())[1][0].status, "done")
        foreign_row = await self._reserve_foreign_after_done()
        self.pg.info.update(expire=_now() + 3600)
        with patch(
            "app.services.service_reservation_runner.get_all_settings",
            new=AsyncMock(return_value={**ON, "service_reservation_ahead_hours": "2"}),
        ):
            await self.tick(foreign_row.id)
        self.assertEqual((await self.state())[1][1].status, "reserved")

    async def _reserve_foreign_after_done(self):
        self.pg.info.update(status="active", expire=_now() + 5 * DAY, used_traffic=0)
        return await self.reserve(self.foreign_id)


class StaffScopeTests(unittest.TestCase):
    def test_shop_staff_needs_the_reservations_permission(self):
        without = {"role": "reseller", "permissions": ["broadcast"], "bot_user_id": 42}
        with_perm = {"role": "reseller", "permissions": ["reservations"], "bot_user_id": 42}
        self.assertFalse(can_manage_reservations(without))
        with self.assertRaises(PermissionError):
            reservation_scope(without)
        self.assertEqual(reservation_scope(with_perm), 42)

    def test_the_owner_sees_the_platform_desk_only(self):
        owner = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active"}
        self.assertIsNone(reservation_scope(owner))

    def test_a_bare_admin_label_is_not_the_owner(self):
        self.assertFalse(can_manage_reservations({"role": "admin", "username": "x"}))


class ReservationMigrationTests(unittest.TestCase):
    def test_upgrade_repeat_and_downgrade_keep_existing_rows(self):
        spec = importlib.util.spec_from_file_location("reservation_migration", ROOT / "alembic/versions/0163_service_reservations.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE plans (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE orders (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE user_services (id INTEGER PRIMARY KEY, pg_username TEXT)"))
            conn.execute(text("INSERT INTO user_services VALUES (1, 'old-service')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                indexes = {index["name"] for index in inspect(conn).get_indexes("service_reservations")}
                self.assertIn("uq_service_reservations_open", indexes)
                migration.downgrade()
                self.assertNotIn("service_reservations", inspect(conn).get_table_names())
                self.assertEqual(conn.execute(text("SELECT pg_username FROM user_services")).scalar(), "old-service")
                migration.upgrade()
                self.assertIn("service_reservations", inspect(conn).get_table_names())
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
