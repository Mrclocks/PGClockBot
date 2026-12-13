"""A sales plan's PasarGuard device (HWID) limit: saved, checked against the role, and written.

The plan's value wins: every new service gets it (a template plan as an edit right after the
create), a renewal freezes it with the rest of its terms and clears extra devices first, and a
shop role cannot get around its device bounds through a template.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Base, BotUser, Order, Plan, UserService
from app.services.device_limit import PANEL_DEFAULT, UNLIMITED_DEVICES, DeviceLimit, HwidPolicy
from app.services.orders import deliver_order, pay_with_wallet, renew_service_with_plan
from app.services.pasarguard import PasarGuardError
from app.services.pg_quota import PgQuotaError, assert_can_create_user, assert_plan_devices_within_limits
from app.services.plan_hwid import (
    device_limit_from_bot_text,
    device_limit_from_form,
    device_limit_from_import,
    make_room_for_device_limit,
    plan_device_label,
    renewal_device_summary,
    set_plan_device_limit,
    template_followup_payload,
)
from app.services.service_renewals import calculate_renewal, renewal_terms
from tests.postgres_support import scoped_sync_engine
from tests.test_paid_order_recovery import FakePanel, RecoveryFixture
from tests.test_paid_order_undelivered import UndeliveredPaidOrderTestCase
from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
GB = 1024**3
SHOP_STAFF = {"role": "reseller", "pg_admin_username": "shop"}
CAP_TWO = DeviceLimit(HwidPolicy.LIMIT, 2)


def plan_with(limit: DeviceLimit, **fields) -> SimpleNamespace:
    plan = SimpleNamespace(pg_template_id=None, data_limit_gb=10, duration_days=30, **fields)
    set_plan_device_limit(plan, limit)
    return plan


class PlanFormTests(unittest.TestCase):
    def test_form_choices(self) -> None:
        self.assertIsNone(device_limit_from_form({}), "a form without the field keeps the plan's value")
        self.assertEqual(device_limit_from_form({"hwid_policy": "panel", "hwid_limit": "4"}), PANEL_DEFAULT)
        self.assertEqual(device_limit_from_form({"hwid_policy": "unlimited", "hwid_limit": "4"}), UNLIMITED_DEVICES)
        self.assertEqual(device_limit_from_form({"hwid_policy": "limit", "hwid_limit": "۳"}).limit, 3)

    def test_invalid_form_values_are_refused(self) -> None:
        for form in (
            {"hwid_policy": "limit", "hwid_limit": ""},
            {"hwid_policy": "limit", "hwid_limit": "0"},
            {"hwid_policy": "limit", "hwid_limit": "101"},
            {"hwid_policy": "limit", "hwid_limit": "2.5"},
            {"hwid_policy": "<script>", "hwid_limit": "2"},
        ):
            with self.subTest(form=form):
                with self.assertRaises(ValueError):
                    device_limit_from_form(form)

    def test_bot_text(self) -> None:
        self.assertEqual(device_limit_from_bot_text("-"), PANEL_DEFAULT)
        self.assertEqual(device_limit_from_bot_text("0"), UNLIMITED_DEVICES)
        self.assertEqual(device_limit_from_bot_text("۲"), CAP_TWO)
        for text in ("", "abc", "-3", None):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    device_limit_from_bot_text(text)

    def test_bundles_from_before_device_limits_import_as_panel_default(self) -> None:
        self.assertEqual(device_limit_from_import({"name": "old"}), PANEL_DEFAULT)
        self.assertEqual(device_limit_from_import({"hwid_policy": "limit", "hwid_limit": 2}), CAP_TWO)
        with self.assertRaises(ValueError):
            device_limit_from_import({"hwid_policy": "limit", "hwid_limit": True})

    def test_customer_label_only_when_the_plan_sets_one(self) -> None:
        self.assertIsNone(plan_device_label(plan_with(PANEL_DEFAULT)))
        self.assertEqual(plan_device_label(plan_with(CAP_TWO)), "۲ دستگاه")


class TemplateFollowupTests(unittest.TestCase):
    def test_group_plans_need_no_followup(self) -> None:
        self.assertEqual(template_followup_payload(plan_with(CAP_TWO), is_custom=False, data_limit=1, expire_ts=1), {})

    def test_template_plan_keeps_the_templates_limit_by_default(self) -> None:
        plan = plan_with(PANEL_DEFAULT)
        plan.pg_template_id = 3
        self.assertEqual(template_followup_payload(plan, is_custom=False, data_limit=None, expire_ts=None), {})

    def test_template_plan_writes_its_own_limit(self) -> None:
        for limit, sent in ((CAP_TWO, 2), (UNLIMITED_DEVICES, 0)):
            plan = plan_with(limit)
            plan.pg_template_id = 3
            with self.subTest(limit=limit):
                self.assertEqual(template_followup_payload(plan, is_custom=False, data_limit=None, expire_ts=None),
                                 {"hwid_limit": sent})

    def test_custom_order_writes_volume_expiry_and_devices_together(self) -> None:
        plan = plan_with(CAP_TWO)
        plan.pg_template_id = 3
        payload = template_followup_payload(plan, is_custom=True, data_limit=5 * GB, expire_ts=1_900_000_000)
        self.assertEqual((payload["data_limit"], payload["hwid_limit"]), (5 * GB, 2))


class RenewalTermsTests(unittest.TestCase):
    INFO = {"status": "active", "data_limit": 10 * GB, "used_traffic": GB, "expire": 1_900_000_000}

    def test_plan_without_a_limit_leaves_the_users_own(self) -> None:
        terms = renewal_terms(plan_with(PANEL_DEFAULT))
        self.assertNotIn("hwid_limit", terms, "quotes issued before device limits still match")
        self.assertNotIn("hwid_limit", calculate_renewal(self.INFO, terms, now=1_800_000_000)["payload"])

    def test_plan_limit_is_frozen_and_written(self) -> None:
        plan = plan_with(CAP_TWO)
        terms = renewal_terms(plan)
        set_plan_device_limit(plan, UNLIMITED_DEVICES)
        result = calculate_renewal({**self.INFO, "hwid_limit": 5}, terms, now=1_800_000_000)
        self.assertEqual(result["payload"]["hwid_limit"], 2, "a later plan edit cannot change a paid renewal")
        self.assertTrue(any("بازنشانی" in warning for warning in result["warnings"]))

    def test_no_reset_warning_when_the_limit_does_not_go_down(self) -> None:
        terms = {"hwid_limit": 3}
        self.assertEqual(renewal_device_summary(2, terms)[1], [])
        self.assertEqual(renewal_device_summary(3, terms)[1], [])
        self.assertTrue(renewal_device_summary(0, terms)[1], "from unlimited to a cap")
        self.assertTrue(renewal_device_summary(None, terms)[1], "from the panel default to a cap")
        self.assertEqual(renewal_device_summary(None, {"hwid_limit": 0}), ([("دستگاه پس از تمدید", "نامحدود")], []))
        self.assertEqual(renewal_device_summary(None, {"hwid_limit": True}), ([], []), "a forged value is ignored")


class MakeRoomTests(unittest.IsolatedAsyncioTestCase):
    def panel(self, count: int) -> SimpleNamespace:
        return SimpleNamespace(get_user_hwids=AsyncMock(return_value={"count": count, "hwids": []}),
                               reset_user_hwids=AsyncMock(return_value={"count": count}))

    async def test_extra_devices_are_reset_before_a_lower_limit(self) -> None:
        pg = self.panel(4)
        self.assertTrue(await make_room_for_device_limit(pg, 9, 2))
        pg.reset_user_hwids.assert_awaited_once_with(9)

    async def test_devices_within_the_limit_stay(self) -> None:
        pg = self.panel(2)
        self.assertFalse(await make_room_for_device_limit(pg, 9, 2))
        pg.reset_user_hwids.assert_not_awaited()

    async def test_no_cap_reads_nothing(self) -> None:
        for limit in (None, 0):
            pg = self.panel(9)
            self.assertFalse(await make_room_for_device_limit(pg, 9, limit))
            pg.get_user_hwids.assert_not_awaited()

    async def test_missing_device_permission_leaves_the_decision_to_the_panel(self) -> None:
        pg = self.panel(9)
        pg.get_user_hwids.side_effect = PasarGuardError("forbidden", 403)
        self.assertFalse(await make_room_for_device_limit(pg, 9, 2))
        pg.reset_user_hwids.assert_not_awaited()
        pg.get_user_hwids.side_effect = PasarGuardError("server", 500)
        with self.assertRaises(PasarGuardError):
            await make_room_for_device_limit(pg, 9, 2)


def run_role_check(coro_factory, limits: dict, *, template: dict | None = None, **role_extra) -> str | None:
    admin = {"username": "shop", "status": "active", "total_users": 0}
    role = {"id": 5, "is_owner": False, "limits": limits, "hwid": {"mode": "disabled"}, **role_extra}
    pg = SimpleNamespace(get_user_template=AsyncMock(return_value=template or {}))
    with (
        patch("app.services.pg_quota._load_admin_and_role", new=AsyncMock(return_value=(admin, role))),
        patch("app.services.pg_quota._quota_pg_client", new=AsyncMock(return_value=pg)),
    ):
        try:
            asyncio.run(coro_factory())
        except PgQuotaError as exc:
            return exc.message
    return None


class RoleDeviceBoundsTests(unittest.TestCase):
    def check_plan(self, limit: DeviceLimit, limits: dict, *, template_id: int | None = None, **kwargs):
        return run_role_check(
            lambda: assert_plan_devices_within_limits(SHOP_STAFF, limit, template_id=template_id), limits, **kwargs
        )

    def test_group_plan_limit_follows_the_role_bounds(self) -> None:
        bounds = {"min_hwid_per_user": 1, "max_hwid_per_user": 3}
        self.assertIsNone(self.check_plan(CAP_TWO, bounds))
        self.assertIsNotNone(self.check_plan(DeviceLimit(HwidPolicy.LIMIT, 5), bounds))
        self.assertIsNotNone(self.check_plan(UNLIMITED_DEVICES, bounds))
        self.assertIsNone(self.check_plan(UNLIMITED_DEVICES, {}))

    def test_template_only_role_cannot_set_a_plan_limit(self) -> None:
        access = {"access": {"require_template": True}}
        self.assertIsNotNone(self.check_plan(CAP_TWO, {}, **access))
        self.assertIsNotNone(self.check_plan(CAP_TWO, {}, template_id=4, **access))
        self.assertIsNone(self.check_plan(PANEL_DEFAULT, {}, template_id=4, **access))

    def test_template_cannot_carry_more_devices_than_the_role_allows(self) -> None:
        bounds = {"max_hwid_per_user": 2}
        self.assertIsNotNone(self.check_plan(PANEL_DEFAULT, bounds, template_id=4, template={"hwid_limit": 10}))
        self.assertIsNotNone(self.check_plan(PANEL_DEFAULT, bounds, template_id=4, template={"hwid_limit": 0}))
        self.assertIsNone(self.check_plan(PANEL_DEFAULT, bounds, template_id=4, template={"hwid_limit": 2}))
        self.assertIsNone(self.check_plan(CAP_TWO, bounds, template_id=4, template={"hwid_limit": 10}),
                          "the plan's own limit replaces the template's")

    def test_delivery_from_a_template_is_held_to_the_role_bounds(self) -> None:
        def deliver():
            return assert_can_create_user(SHOP_STAFF, from_template=True, template_id=4)

        self.assertIsNotNone(run_role_check(deliver, {"max_hwid_per_user": 2}, template={"hwid_limit": 9}))
        self.assertIsNone(run_role_check(deliver, {"max_hwid_per_user": 2}, template={"hwid_limit": 1}))

    def test_unreadable_template_fails_closed(self) -> None:
        admin = {"username": "shop", "status": "active"}
        role = {"is_owner": False, "limits": {"max_hwid_per_user": 2}}
        pg = SimpleNamespace(get_user_template=AsyncMock(side_effect=PasarGuardError("down", 502)))
        with (
            patch("app.services.pg_quota._load_admin_and_role", new=AsyncMock(return_value=(admin, role))),
            patch("app.services.pg_quota._quota_pg_client", new=AsyncMock(return_value=pg)),
        ):
            with self.assertRaises(PgQuotaError):
                asyncio.run(assert_plan_devices_within_limits(SHOP_STAFF, PANEL_DEFAULT, template_id=4))

    def test_panel_default_without_template_needs_no_panel_lookup(self) -> None:
        load = AsyncMock(side_effect=AssertionError("must not read the role"))
        with patch("app.services.pg_quota._load_admin_and_role", new=load):
            asyncio.run(assert_plan_devices_within_limits(SHOP_STAFF, PANEL_DEFAULT, template_id=None))
        load.assert_not_awaited()

    def test_owner_role_is_not_limited(self) -> None:
        self.assertIsNone(run_role_check(
            lambda: assert_plan_devices_within_limits(SHOP_STAFF, UNLIMITED_DEVICES, template_id=None),
            {"max_hwid_per_user": 1}, is_owner=True,
        ))


PANEL_USER = {"id": 9, "username": "u9", "subscription_url": "https://x/sub/t", "status": "active",
              "data_limit": 0, "expire": None, "used_traffic": 0}


class DeliveryWritesThePlanLimitTests(UndeliveredPaidOrderTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg.create_user = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.create_user_from_template = AsyncMock(return_value=dict(PANEL_USER))
        self.pg.modify_user_by_id = AsyncMock(return_value=dict(PANEL_USER))

    async def deliver(self, limit: DeviceLimit, *, template: bool) -> None:
        plan = await self.session.get(Plan, 1)
        set_plan_device_limit(plan, limit)
        if not template:
            plan.pg_template_id, plan.pg_group_ids = None, "4"
        self.session.add(Order(id=60, user_id=1, plan_id=1, amount=10, status="paid"))
        await self.session.commit()
        await deliver_order(self.session, await self.session.get(Order, 60))

    async def test_group_plan_creates_the_user_with_the_limit(self) -> None:
        await self.deliver(UNLIMITED_DEVICES, template=False)
        self.assertEqual(self.pg.create_user.await_args.args[0]["hwid_limit"], 0)
        self.pg.modify_user_by_id.assert_not_awaited()

    async def test_template_plan_writes_its_limit_after_the_create(self) -> None:
        await self.deliver(CAP_TWO, template=True)
        self.pg.modify_user_by_id.assert_awaited_once_with(9, {"hwid_limit": 2})

    async def test_template_plan_without_a_limit_sends_nothing_more(self) -> None:
        await self.deliver(PANEL_DEFAULT, template=True)
        self.pg.modify_user_by_id.assert_not_awaited()


class DevicePanel(FakePanel):
    def __init__(self) -> None:
        super().__init__()
        self.device_count = 4
        self.get_user_hwids = AsyncMock(side_effect=lambda _uid: {"count": self.device_count, "hwids": []})
        self.reset_user_hwids = AsyncMock(side_effect=self._reset)

    async def _reset(self, _uid: int) -> dict:
        self.device_count = 0
        return {"count": 4}


class RenewalWritesThePlanLimitTests(RecoveryFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg = DevicePanel()
        patcher = patch("app.services.orders.get_pg", return_value=self.pg)
        patcher.start()
        self.addCleanup(patcher.stop)
        plan = await self.session.get(Plan, 1)
        set_plan_device_limit(plan, CAP_TWO)
        await self.session.commit()

    async def renew(self) -> Order:
        order = await renew_service_with_plan(self.session, user_id=1, service=await self.session.get(UserService, 1),
                                              plan=await self.session.get(Plan, 1))
        return await pay_with_wallet(self.session, order, await self.session.get(BotUser, 1))

    async def test_renewal_clears_extra_devices_then_writes_the_frozen_limit(self) -> None:
        order_id = int((await renew_service_with_plan(
            self.session, user_id=1, service=await self.session.get(UserService, 1),
            plan=await self.session.get(Plan, 1))).id)
        plan = await self.session.get(Plan, 1)
        set_plan_device_limit(plan, UNLIMITED_DEVICES)
        await self.session.commit()
        delivered = await pay_with_wallet(self.session, await self.session.get(Order, order_id),
                                          await self.session.get(BotUser, 1))
        self.assertEqual(delivered.status, "delivered")
        self.assertEqual(self.pg.writes[-1]["hwid_limit"], 2, "the limit paid for, not the later edit")
        self.pg.reset_user_hwids.assert_awaited_once_with(10)
        saved = json.loads((await self.session.get(Order, order_id)).renewal_snapshot)
        self.assertEqual(saved["target"]["hwid_limit"], 2)

    async def test_renewal_within_the_device_count_resets_nothing(self) -> None:
        self.pg.device_count = 1
        await self.renew()
        self.pg.reset_user_hwids.assert_not_awaited()


class PlanRoutesTests(RoutesHarness):
    """The web plan forms save the device limit for the signed-in shop only."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with AsyncSession(bind=self.engine, expire_on_commit=False) as session:
            session.add_all([
                BotUser(id=6, telegram_id=106, referral_code="shop6", role="reseller"),
            ])
            await session.flush()
            session.add_all([
                Plan(id=31, name="Mine", price=1, pg_group_ids="4", owner_reseller_id=5),
                Plan(id=32, name="Theirs", price=1, pg_group_ids="4", owner_reseller_id=6),
            ])
            await session.commit()
        self.role_check = AsyncMock()
        for target, value in (
            ("app.services.plan_hwid.assert_plan_devices_within_limits", self.role_check),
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

    def form(self, **device) -> dict:
        return {"name": "Mine", "price": "1", "duration_days": "30", "data_limit_gb": "10", "mode": "custom",
                "group_4": "4", **device}

    async def test_edit_saves_the_limit(self) -> None:
        response = await self.post("/plans/31/edit", self.form(hwid_policy="limit", hwid_limit="3"))
        self.assertEqual(response.status_code, 303)
        saved = await self.plan(31)
        self.assertEqual((saved.hwid_policy, saved.hwid_limit), ("limit", 3))
        self.role_check.assert_awaited()

    async def test_invalid_limit_changes_nothing(self) -> None:
        response = await self.post("/plans/31/edit", self.form(hwid_policy="limit", hwid_limit="0"))
        self.assertIn("err=", unquote(response.headers.get("location", "")))
        self.assertEqual((await self.plan(31)).hwid_policy, "panel")

    async def test_role_refusal_changes_nothing(self) -> None:
        self.role_check.side_effect = PgQuotaError("سقف دستگاه نقش")
        response = await self.post("/plans/31/edit", self.form(hwid_policy="unlimited"))
        self.assertIn("سقف دستگاه نقش", unquote(response.headers.get("location", "")))
        self.assertEqual((await self.plan(31)).hwid_policy, "panel")

    async def test_another_shops_plan_cannot_be_changed(self) -> None:
        await self.post("/plans/32/edit", self.form(hwid_policy="unlimited"))
        self.assertEqual((await self.plan(32)).hwid_policy, "panel")

    async def test_create_saves_the_limit(self) -> None:
        response = await self.post("/plans", self.form(name="New", hwid_policy="unlimited"))
        self.assertEqual(response.status_code, 303, unquote(response.headers.get("location", "")))
        async with AsyncSession(bind=self.engine) as session:
            created = await session.scalar(select(Plan).where(Plan.name == "New"))
        self.assertEqual((created.hwid_policy, created.hwid_limit, created.owner_reseller_id), ("unlimited", None, 5))


class PlanDeviceColumnsTests(unittest.TestCase):
    def test_database_refuses_an_inconsistent_limit(self) -> None:
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        for policy, limit in (("limit", None), ("limit", 0), ("limit", 101), ("panel", 2), ("unlimited", 0), ("x", None)):
            with self.subTest(policy=policy, limit=limit):
                with self.assertRaises(IntegrityError), engine.begin() as conn:
                    conn.execute(sa.insert(Plan.__table__).values(
                        name="p", price=1, hwid_policy=policy, hwid_limit=limit))

    def test_migration_upgrades_twice_and_downgrades_keeping_rows(self) -> None:
        path = ROOT / "alembic/versions/0171_plan_device_limit.py"
        spec = importlib.util.spec_from_file_location("plan_device_limit_migration", path)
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
            row = conn.execute(sa.text("SELECT hwid_policy, hwid_limit FROM plans WHERE id = 1")).one()
            self.assertEqual(tuple(row), ("panel", None), "existing plans keep sending nothing")
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(sa.text("UPDATE plans SET hwid_policy = 'limit' WHERE id = 1"))
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("plans")}
            self.assertFalse({"hwid_policy", "hwid_limit"} & columns)
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM plans")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
