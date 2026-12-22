"""A group plan can start its service at the first connection: saved, checked against the role, and written.

Delivery creates the PasarGuard user «on hold» with the plan's period and the longest wait; a template
plan or an unlimited period starts at once whatever the plan stores; a shop role's on-hold timeout
bounds are held at save and at delivery; a renewal keeps a started service running.
"""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.handlers import plan_start_bot
from app.db.models import Base, BotUser, Order, Plan, ResellerProfile
from app.services.orders import deliver_order
from app.services.pasarguard import OnHoldStart, build_user_create_payload
from app.services.pg_quota import PgQuotaError, assert_can_create_user, assert_plan_start_within_limits
from app.services.plan_start import (
    AT_PURCHASE,
    PlanStart,
    customer_start_label,
    delivery_on_hold,
    delivery_wait_seconds,
    plan_start_status,
    set_plan_start,
    start_export,
    start_from_form,
    start_from_import,
)
from app.services.service_renewals import calculate_renewal, renewal_terms
from app.services.shop_bundle import _plan_from_import
from tests.postgres_support import scoped_async_engine, scoped_sync_engine
from tests.test_paid_order_undelivered import UndeliveredPaidOrderTestCase
from tests.test_plan_device_limit import run_role_check
from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400
SHOP_STAFF = {"role": "reseller", "pg_admin_username": "shop"}
WEEK_WAIT = PlanStart(True, 7)
NOW = 1_800_000_000


def plan_with(start: PlanStart, **fields) -> SimpleNamespace:
    values = {"pg_template_id": None, "duration_days": 30, "data_limit_gb": 10, **fields}
    plan = SimpleNamespace(**values)
    set_plan_start(plan, start)
    return plan


class PlanStartInputTests(unittest.TestCase):
    def test_form_choices(self) -> None:
        self.assertIsNone(start_from_form({}), "a form without the field keeps the plan's value")
        self.assertEqual(start_from_form({"start_policy": "purchase", "first_connect_wait_days": ""}), AT_PURCHASE)
        self.assertEqual(start_from_form({"start_policy": "first_connect", "first_connect_wait_days": "۷"}), WEEK_WAIT)
        self.assertEqual(
            start_from_form({"start_policy": "first_connect", "first_connect_wait_days": ""}), PlanStart(True, None)
        )
        self.assertEqual(
            start_from_form({"start_policy": "purchase", "first_connect_wait_days": "7"}), PlanStart(False, 7),
            "the wait is kept for switching back",
        )

    def test_invalid_values_are_refused(self) -> None:
        for form in (
            {"start_policy": "first_connect", "first_connect_wait_days": "0"},
            {"start_policy": "first_connect", "first_connect_wait_days": "366"},
            {"start_policy": "first_connect", "first_connect_wait_days": "2.5"},
            {"start_policy": "first_connect", "first_connect_wait_days": "-3"},
            {"start_policy": "first_connect", "first_connect_wait_days": "abc"},
            {"start_policy": "<script>", "first_connect_wait_days": ""},
        ):
            with self.subTest(form=form):
                with self.assertRaises(ValueError):
                    start_from_form(form)
        for wait in (0, 366, True, 2.5):
            with self.subTest(wait=wait):
                with self.assertRaises(ValueError):
                    PlanStart(True, wait)

    def test_bundles_round_trip_and_old_bundles_start_at_purchase(self) -> None:
        self.assertEqual(start_from_import({}), AT_PURCHASE)
        self.assertEqual(start_from_import(start_export(plan_with(WEEK_WAIT))), WEEK_WAIT)
        for raw in ({"start_on_first_connect": "yes"}, {"start_on_first_connect": True, "first_connect_wait_days": 0},
                    {"start_on_first_connect": True, "first_connect_wait_days": "7"}):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    start_from_import(raw)

    def test_imported_plan_keeps_the_start(self) -> None:
        raw = {"name": "p", "price": 1, "duration_days": 30, "pg_group_ids": "4", **start_export(plan_with(WEEK_WAIT))}
        plan = _plan_from_import(raw, reseller_id=None)
        self.assertEqual((plan.start_on_first_connect, plan.first_connect_wait_days), (True, 7))


class StartAppliesTests(unittest.TestCase):
    def test_group_plan_waits_with_its_period_and_wait(self) -> None:
        on_hold = delivery_on_hold(plan_with(WEEK_WAIT), now_ts=NOW)
        self.assertEqual(on_hold, OnHoldStart(duration_seconds=30 * DAY, timeout_ts=NOW + 7 * DAY))
        self.assertEqual(delivery_wait_seconds(plan_with(WEEK_WAIT)), 7 * DAY)
        self.assertEqual(customer_start_label(plan_with(WEEK_WAIT)), "از اولین اتصال")

    def test_no_cap_sends_no_timeout(self) -> None:
        on_hold = delivery_on_hold(plan_with(PlanStart(True, None)), now_ts=NOW)
        self.assertIsNone(on_hold.timeout_ts)
        self.assertIsNone(delivery_wait_seconds(plan_with(PlanStart(True, None))))

    def test_template_plan_and_unlimited_period_start_at_once(self) -> None:
        for plan in (plan_with(WEEK_WAIT, pg_template_id=3), plan_with(WEEK_WAIT, duration_days=0),
                     plan_with(AT_PURCHASE)):
            with self.subTest(plan=plan):
                self.assertIsNone(delivery_on_hold(plan, now_ts=NOW))
                self.assertIsNone(delivery_wait_seconds(plan))
                self.assertIsNone(customer_start_label(plan))
        self.assertIn("تمپلیت", plan_start_status(plan_with(WEEK_WAIT, pg_template_id=3)))
        self.assertIn("نامحدود", plan_start_status(plan_with(WEEK_WAIT, duration_days=0)))
        self.assertIn("۷ روز", plan_start_status(plan_with(WEEK_WAIT)))

    def test_create_payload_waits_on_hold_without_an_expiry(self) -> None:
        payload = build_user_create_payload(
            username="u1", group_ids=[4], data_limit=10, expire_ts=NOW + 30 * DAY,
            on_hold=OnHoldStart(30 * DAY, NOW + 7 * DAY),
        )
        self.assertEqual(payload["status"], "on_hold")
        self.assertEqual(payload["expire"], 0)
        self.assertEqual(payload["on_hold_expire_duration"], 30 * DAY)
        expected = datetime.fromtimestamp(NOW + 7 * DAY, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        self.assertEqual(payload["on_hold_timeout"], expected)
        self.assertNotIn("on_hold_timeout", build_user_create_payload(username="u", on_hold=OnHoldStart(DAY)))
        with self.assertRaises(ValueError):
            build_user_create_payload(username="u", on_hold=OnHoldStart(0))


class RoleTimeoutBoundsTests(unittest.TestCase):
    def check(self, wait_seconds: int | None, limits: dict, **role_extra) -> str | None:
        return run_role_check(
            lambda: assert_plan_start_within_limits(SHOP_STAFF, wait_seconds=wait_seconds), limits, **role_extra
        )

    def test_wait_follows_the_role_bounds(self) -> None:
        bounds = {"on_hold_timeout_min": 2 * DAY, "on_hold_timeout_max": 14 * DAY}
        self.assertIsNone(self.check(7 * DAY, bounds))
        self.assertIsNotNone(self.check(None, bounds), "a role maximum refuses an endless wait")
        self.assertIsNotNone(self.check(30 * DAY, bounds))
        self.assertIsNotNone(self.check(DAY, bounds))
        self.assertIsNone(self.check(None, {}))

    def test_owner_role_is_not_limited(self) -> None:
        self.assertIsNone(self.check(None, {"on_hold_timeout_max": DAY}, is_owner=True))

    def test_delivery_with_a_wait_passes_a_role_that_caps_the_timeout(self) -> None:
        bounds = {"on_hold_timeout_max": 14 * DAY}

        def deliver(timeout: int | None):
            return lambda: assert_can_create_user(
                SHOP_STAFF, data_limit=GB, expire_ts=int(datetime.now(timezone.utc).timestamp()) + 30 * DAY,
                on_hold_timeout=timeout,
            )

        self.assertIsNone(run_role_check(deliver(7 * DAY), bounds))
        self.assertIsNotNone(run_role_check(deliver(None), bounds), "an ordinary create still sends no timeout")
        self.assertIsNotNone(run_role_check(deliver(30 * DAY), bounds))


GB = 1024**3
PANEL_USER = {"id": 9, "username": "u9", "subscription_url": "https://x/sub/t", "status": "on_hold",
              "data_limit": 0, "expire": None, "on_hold_expire_duration": 30 * DAY, "used_traffic": 0}


class DeliveryTests(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg.create_user = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.create_user_from_template = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.modify_user_by_id = AsyncMock(return_value=dict(PANEL_USER))

    async def deliver(self, start: PlanStart, *, template: bool = False, days: int = 30) -> Order:
        plan = await self.session.get(Plan, 1)
        set_plan_start(plan, start)
        plan.duration_days = days
        if not template:
            plan.pg_template_id, plan.pg_group_ids = None, "4"
        self.session.add(Order(id=60, user_id=1, plan_id=1, amount=10, status="paid", reseller_id=self.shop_id))
        await self.session.commit()
        return await deliver_order(self.session, await self.session.get(Order, 60))

    async def test_group_plan_creates_the_user_on_hold(self) -> None:
        delivered = await self.deliver(WEEK_WAIT)
        self.assertEqual(delivered.status, "delivered")
        payload = self.pg.create_user.await_args.args[0]
        self.assertEqual((payload["status"], payload["expire"]), ("on_hold", 0))
        self.assertEqual(payload["on_hold_expire_duration"], 30 * DAY)
        self.assertIn("on_hold_timeout", payload)

    async def test_plan_starting_at_purchase_is_unchanged(self) -> None:
        await self.deliver(AT_PURCHASE)
        payload = self.pg.create_user.await_args.args[0]
        self.assertEqual(payload["status"], "active")
        self.assertNotIn("on_hold_expire_duration", payload)
        self.assertTrue(payload["expire"])

    async def test_template_plan_ignores_the_stored_start(self) -> None:
        await self.deliver(WEEK_WAIT, template=True)
        self.pg.create_user.assert_not_awaited()
        self.assertNotIn("status", self.pg.create_user_from_template.await_args.args[0])

    async def test_unlimited_period_starts_at_once(self) -> None:
        await self.deliver(WEEK_WAIT, days=0)
        payload = self.pg.create_user.await_args.args[0]
        self.assertEqual(payload["status"], "active")


class ShopDeliveryGateTests(DeliveryTests):
    shop_id = 3

    async def test_shop_gate_checks_the_wait_and_the_period(self) -> None:
        from app.services import orders

        await self.deliver(WEEK_WAIT)
        gate = orders.assert_provision_create.await_args.kwargs
        self.assertEqual(gate["on_hold_timeout"], 7 * DAY)
        self.assertIsNotNone(gate["expire_ts"], "the on-hold period is checked like an expiry")


class RenewalKeepsStartedServicesRunningTests(unittest.TestCase):
    def test_started_service_renewed_onto_a_first_connection_plan_stays_active(self) -> None:
        info = {"status": "active", "used_traffic": 0, "data_limit": 10 * GB, "expire": NOW + 5 * DAY}
        result = calculate_renewal(info, renewal_terms(plan_with(WEEK_WAIT)), now=NOW)
        self.assertEqual(result["payload"]["status"], "active")
        self.assertNotIn("on_hold_expire_duration", result["payload"])

    def test_waiting_service_keeps_waiting(self) -> None:
        info = {"status": "on_hold", "used_traffic": 0, "data_limit": 10 * GB, "expire": None,
                "on_hold_expire_duration": 30 * DAY}
        result = calculate_renewal(info, renewal_terms(plan_with(WEEK_WAIT)), now=NOW)
        self.assertEqual(result["payload"]["status"], "on_hold")
        self.assertEqual(result["payload"]["on_hold_expire_duration"], 60 * DAY)


class PlanRoutesTests(RoutesHarness):
    """The web plan forms save the start for the signed-in shop only."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with AsyncSession(bind=self.engine, expire_on_commit=False) as session:
            session.add(BotUser(id=6, telegram_id=106, referral_code="shop6", role="reseller"))
            await session.flush()
            session.add_all([
                Plan(id=31, name="Mine", price=1, duration_days=30, pg_group_ids="4", owner_reseller_id=5),
                Plan(id=32, name="Theirs", price=1, duration_days=30, pg_group_ids="4", owner_reseller_id=6),
            ])
            await session.commit()
        self.role_check = AsyncMock()
        for target, value in (
            ("app.services.plan_start.assert_plan_start_within_limits", self.role_check),
            ("app.services.plan_hwid.assert_plan_devices_within_limits", AsyncMock()),
            ("app.api.plan_pages.resolve_plan_group_target",
             AsyncMock(return_value=SimpleNamespace(group_csv="4", panel_groups=False))),
            ("app.services.pg_quota.assert_user_plan_within_limits", AsyncMock()),
            ("app.services.authz.can_shop", lambda *_a, **_k: True),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def post(self, path: str, data: dict):
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, headers=headers, data=data)

    async def plan(self, plan_id: int) -> Plan:
        async with AsyncSession(bind=self.engine) as session:
            return await session.get(Plan, plan_id)

    def form(self, **start) -> dict:
        return {"name": "Mine", "price": "1", "duration_days": "30", "data_limit_gb": "10", "mode": "custom",
                "group_4": "4", **start}

    async def test_edit_saves_the_start_after_the_role_check(self) -> None:
        response = await self.post("/plans/31/edit", self.form(start_policy="first_connect", first_connect_wait_days="7"))
        self.assertEqual(response.status_code, 303)
        saved = await self.plan(31)
        self.assertEqual((saved.start_on_first_connect, saved.first_connect_wait_days), (True, 7))
        self.assertEqual(self.role_check.await_args.kwargs["wait_seconds"], 7 * DAY)

    async def test_invalid_wait_changes_nothing(self) -> None:
        response = await self.post("/plans/31/edit", self.form(start_policy="first_connect", first_connect_wait_days="0"))
        self.assertIn("err=", unquote(response.headers.get("location", "")))
        self.assertFalse((await self.plan(31)).start_on_first_connect)

    async def test_role_refusal_changes_nothing(self) -> None:
        self.role_check.side_effect = PgQuotaError("مهلت نقش")
        response = await self.post("/plans/31/edit", self.form(start_policy="first_connect"))
        self.assertIn("مهلت نقش", unquote(response.headers.get("location", "")))
        self.assertFalse((await self.plan(31)).start_on_first_connect)

    async def test_template_plan_needs_no_role_check(self) -> None:
        form = {**self.form(start_policy="first_connect"), "mode": "template", "pg_template_id": "2"}
        with patch("app.services.plans_catalog.plan_template_denial", return_value=None):
            response = await self.post("/plans/31/edit", form)
        self.assertNotIn("err=", unquote(response.headers.get("location", "")))
        self.assertTrue((await self.plan(31)).start_on_first_connect, "stored, and ignored while a template decides")
        self.role_check.assert_not_awaited()

    async def test_another_shops_plan_cannot_be_changed(self) -> None:
        await self.post("/plans/32/edit", self.form(start_policy="first_connect"))
        self.assertFalse((await self.plan(32)).start_on_first_connect)

    async def test_create_saves_the_start(self) -> None:
        response = await self.post("/plans", self.form(name="New", start_policy="first_connect"))
        self.assertEqual(response.status_code, 303, unquote(response.headers.get("location", "")))
        async with AsyncSession(bind=self.engine) as session:
            created = await session.scalar(select(Plan).where(Plan.name == "New"))
        self.assertEqual((created.start_on_first_connect, created.first_connect_wait_days, created.owner_reseller_id),
                         (True, None, 5))


def _callback(data: str) -> SimpleNamespace:
    return SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock()))


class BotScreenTests(unittest.IsolatedAsyncioTestCase):
    """The shop bot's start screen: one tap per choice, this shop's plans only, the role checked."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.session.close)
        self.session.add_all([
            BotUser(id=5, telegram_id=55, referral_code="s5", role="reseller"),
            BotUser(id=6, telegram_id=66, referral_code="s6", role="reseller"),
        ])
        await self.session.flush()
        self.profile = ResellerProfile(user_id=5, pg_admin_username="shop5", is_active=True)
        self.session.add_all([
            self.profile,
            Plan(id=41, name="<b>Mine</b>", price=1, duration_days=30, pg_group_ids="4", owner_reseller_id=5),
            Plan(id=42, name="Theirs", price=1, duration_days=30, pg_group_ids="4", owner_reseller_id=6),
            Plan(id=43, name="Template", price=1, duration_days=30, pg_template_id=2, owner_reseller_id=5),
        ])
        await self.session.commit()
        self.role_check = AsyncMock()
        self.edit = AsyncMock()
        for target, value in (
            ("app.bot.handlers.plan_start_bot.load_reseller_actor", AsyncMock(return_value=(5, self.profile))),
            ("app.bot.handlers.plan_start_bot.has_bot_perm", lambda *_a: True),
            ("app.bot.handlers.plan_start_bot.is_platform_admin", lambda *_a: False),
            ("app.bot.handlers.plan_start_bot.safe_edit_text", self.edit),
            ("app.services.plan_start.assert_plan_start_within_limits", self.role_check),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = await self.session.get(BotUser, 5)

    async def tap(self, data: str) -> SimpleNamespace:
        callback = _callback(data)
        handler = {
            plan_start_bot.VIEW: plan_start_bot.start_view,
            plan_start_bot.MODE: plan_start_bot.start_mode,
            plan_start_bot.WAIT: plan_start_bot.start_wait,
        }[data[:6]]
        await handler(callback, self.session, self.user, is_reseller_bot=True, reseller_owner_id=5)
        return callback

    async def plan(self, plan_id: int) -> Plan:
        await self.session.refresh(await self.session.get(Plan, plan_id))
        return await self.session.get(Plan, plan_id)

    async def test_taps_save_the_start_and_wait_with_the_shop_role(self) -> None:
        await self.tap("pst:m:1:41")
        await self.tap("pst:w:14:41")
        saved = await self.plan(41)
        self.assertEqual((saved.start_on_first_connect, saved.first_connect_wait_days), (True, 14))
        self.assertEqual(self.role_check.await_args.args[0]["pg_admin_username"], "shop5")
        self.assertEqual(self.role_check.await_args.kwargs["wait_seconds"], 14 * DAY)
        await self.tap("pst:w:0:41")
        self.assertIsNone((await self.plan(41)).first_connect_wait_days)

    async def test_screen_escapes_the_plan_name(self) -> None:
        await self.tap("pst:v:41")
        text = self.edit.await_args.args[1]
        self.assertIn("&lt;b&gt;Mine&lt;/b&gt;", text)

    async def test_first_connection_screen_warns_that_hosts_must_serve_on_hold(self) -> None:
        await self.tap("pst:v:41")
        self.assertNotIn("On Hold", self.edit.await_args.args[1])
        await self.tap("pst:m:1:41")
        self.assertIn("Status", self.edit.await_args.args[1])
        self.assertIn("On Hold", self.edit.await_args.args[1])

    async def test_role_refusal_changes_nothing(self) -> None:
        self.role_check.side_effect = PgQuotaError("مهلت نقش")
        callback = await self.tap("pst:m:1:41")
        self.assertIn("مهلت نقش", callback.answer.await_args.args[0])
        self.assertFalse((await self.plan(41)).start_on_first_connect)

    async def test_other_shops_plan_and_unlisted_wait_are_refused(self) -> None:
        await self.tap("pst:m:1:42")
        self.assertFalse((await self.plan(42)).start_on_first_connect)
        await self.tap("pst:w:45:41")
        self.assertIsNone((await self.plan(41)).first_connect_wait_days)

    async def test_template_plan_offers_no_choice(self) -> None:
        await self.tap("pst:m:1:43")
        self.assertFalse((await self.plan(43)).start_on_first_connect)
        await self.tap("pst:v:43")
        markup = self.edit.await_args.kwargs["reply_markup"]
        self.assertEqual(len(markup.inline_keyboard), 1, "only the way back")


class PlanStartFieldTemplateTests(unittest.TestCase):
    def render(self, **kwargs: object) -> str:
        from app.api.app import templates  # the panel's own environment, with its filters

        macro = templates.env.get_template("_plan_start_field.html").module.plan_start_field
        return str(macro("p", "p-mode", **kwargs))

    def test_wait_field_tells_the_operator_to_tick_on_hold_in_the_host_status(self) -> None:
        html_out = self.render(on_first_connect=True, wait_days=7)
        self.assertIn('data-ds-show-when="#p-start-policy:first_connect"', html_out)
        self.assertIn("Status", html_out)
        self.assertIn("On Hold", html_out)


class PlanStartColumnsTests(unittest.TestCase):
    def test_database_refuses_a_wait_out_of_range(self) -> None:
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        for wait in (0, 366, -1):
            with self.subTest(wait=wait):
                with self.assertRaises(IntegrityError), engine.begin() as conn:
                    conn.execute(sa.insert(Plan.__table__).values(name="p", price=1, first_connect_wait_days=wait))

    def test_migration_upgrades_twice_and_downgrades_keeping_rows(self) -> None:
        path = ROOT / "alembic/versions/0182_plan_first_connect_start.py"
        spec = importlib.util.spec_from_file_location("plan_first_connect_start_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE plans (id INTEGER PRIMARY KEY, name VARCHAR(128))"))
            conn.execute(sa.text("INSERT INTO plans (id, name) VALUES (1, 'old')"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            row = conn.execute(sa.text("SELECT start_on_first_connect, first_connect_wait_days FROM plans")).one()
            self.assertEqual(tuple(row), (False, None), "existing plans keep starting at purchase")
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(sa.text("UPDATE plans SET first_connect_wait_days = 400 WHERE id = 1"))
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("plans")}
            self.assertFalse({"start_on_first_connect", "first_connect_wait_days"} & columns)
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM plans")).scalar(), 1)
