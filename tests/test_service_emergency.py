"""Emergency service: eligibility, one gift per turn, saved targets, unknown panel outcomes and shop isolation."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    BotUser,
    Order,
    Plan,
    ResellerProfile,
    ResellerSetting,
    ServiceEmergency,
    Setting,
    UserService,
    WalletTransaction,
)
from app.services.panel_sidebar_cache import invalidate_sidebar_counts
from app.services.pasarguard import PasarGuardError
from app.services.service_emergency import (
    STATUS_APPLIED,
    STATUS_PENDING,
    STATUS_REJECTED,
    STATUS_REVIEW,
    EmergencyError,
    approve_emergency,
    compute_targets,
    reject_emergency,
    request_emergency,
)
from app.services.service_emergency_settings import emergency_policy
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
GB = 1024**3
SHOP = 7
ON = {"service_emergency_enabled": "1", "service_emergency_plans": "all"}
AUTO = {**ON, "service_emergency_auto": "1"}


class FakePanel:
    """A user whose 10 GB ran out; its expiry is still two days away."""

    def __init__(self) -> None:
        self.info = {"id": 500, "status": "limited", "expire": int((NOW + timedelta(days=2)).timestamp()),
                     "data_limit": 10 * GB, "used_traffic": 10 * GB}
        self.writes: list[dict] = []
        self.fail: Exception | None = None

    async def get_user_by_id(self, user_id: int, *, use_cache: bool = True) -> dict:
        return {**self.info, "id": user_id}

    async def modify_user_by_id(self, user_id: int, payload: dict) -> dict:
        if self.fail is not None:
            raise self.fail
        self.writes.append(payload)
        return {"id": user_id, **payload}


class EmergencyCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=1001, referral_code="c1"),
                BotUser(id=2, telegram_id=1002, referral_code="c2"),
                Plan(id=1, name="month", price=100_000, duration_days=30, data_limit_gb=10),
                Plan(id=2, name="trial", price=0, duration_days=1, data_limit_gb=1, is_trial=True),
            ])
            await session.flush()
            session.add_all([
                Order(id=1, user_id=1, plan_id=1, amount=100_000, status="delivered"),
                UserService(id=10, bot_user_id=1, plan_id=1, pg_user_id=500, pg_username="a", remark="order:1"),
                UserService(id=11, bot_user_id=1, plan_id=2, pg_user_id=501, pg_username="t"),
                UserService(id=20, bot_user_id=1, plan_id=1, pg_user_id=600, pg_username="s", shop_id=SHOP),
            ])
            await session.commit()
        self.panel = FakePanel()
        for target in ("app.services.service_emergency.get_pg",):
            patcher = patch(target, return_value=self.panel)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("app.services.service_emergency.get_pg_for_reseller", AsyncMock(return_value=self.panel))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def ask(self, ui: dict, *, service_id: int = 10, shop_id: int | None = None, user_id: int = 1,
                  now: datetime = NOW) -> ServiceEmergency:
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            return await request_emergency(session, user, service_id, shop_id=shop_id, ui=ui, now=now)

    async def approve(self, emergency_id: int, ui: dict = ON, *, shop_id: int | None = None) -> ServiceEmergency:
        async with self.Session() as session:
            return await approve_emergency(session, emergency_id, shop_id=shop_id, actor="admin", ui=ui, now=NOW)

    async def rows(self) -> list[ServiceEmergency]:
        async with self.Session() as session:
            return list(await session.scalars(select(ServiceEmergency).order_by(ServiceEmergency.id)))


class EligibilityTests(EmergencyCase):
    async def test_off_by_default_and_refused_without_writing(self) -> None:
        with self.assertRaises(EmergencyError):
            await self.ask({})
        self.assertEqual(await self.rows(), [])

    async def test_trial_plan_other_customer_and_active_service_are_refused(self) -> None:
        for kwargs in ({"service_id": 11}, {"user_id": 2}):
            with self.subTest(**kwargs), self.assertRaises(EmergencyError):
                await self.ask(ON, **kwargs)
        self.panel.info.update(status="active", used_traffic=GB)
        with self.assertRaisesRegex(EmergencyError, "هنوز"):
            await self.ask(ON)
        self.assertEqual(await self.rows(), [])

    async def test_a_new_customer_without_a_paid_order_is_refused(self) -> None:
        with self.assertRaises(EmergencyError):
            await self.ask({**ON, "service_emergency_min_orders": "2"})

    async def test_one_open_request_and_one_turn_per_cooldown(self) -> None:
        first = await self.ask(ON)
        with self.assertRaises(EmergencyError):
            await self.ask(ON)
        await self.approve(first.id)
        with self.assertRaisesRegex(EmergencyError, "۳۰ روز"):
            await self.ask(ON, now=NOW + timedelta(days=5))
        self.assertEqual(len(await self.rows()), 1)

    async def test_a_shop_service_is_off_until_the_owner_allows_shops(self) -> None:
        async with self.Session() as session:
            session.add(Order(id=2, user_id=1, plan_id=1, amount=100_000, status="delivered", reseller_id=SHOP))
            await session.commit()
        with self.assertRaises(EmergencyError):
            await self.ask(ON, service_id=20, shop_id=SHOP)
        async with self.Session() as session:
            session.add(Setting(key="service_emergency_shops", value="1"))
            await session.commit()
        row = await self.ask(ON, service_id=20, shop_id=SHOP)
        self.assertEqual((row.status, row.shop_id), (STATUS_PENDING, SHOP))
        with self.assertRaises(EmergencyError):
            await self.ask(ON, service_id=20, shop_id=None)


class ApplyTests(EmergencyCase):
    async def test_approval_writes_absolute_targets_once(self) -> None:
        row = await self.ask(ON)
        done = await self.approve(row.id)
        self.assertEqual(done.status, STATUS_APPLIED)
        expected_expire = int((NOW + timedelta(days=2)).timestamp()) + 24 * 3600
        self.assertEqual(self.panel.writes, [{"status": "active", "expire": expected_expire, "data_limit": 11 * GB}])
        again = await self.approve(row.id)
        self.assertEqual(again.status, STATUS_APPLIED)
        self.assertEqual(len(self.panel.writes), 1)

    async def test_automatic_desk_applies_at_once(self) -> None:
        row = await self.ask(AUTO)
        self.assertEqual(row.status, STATUS_APPLIED)
        self.assertEqual(len(self.panel.writes), 1)

    async def test_concurrent_approvals_write_the_panel_once(self) -> None:
        row = await self.ask(ON)
        results = await asyncio.gather(*(self.approve(row.id) for _ in range(3)), return_exceptions=True)
        self.assertTrue(any(isinstance(r, ServiceEmergency) for r in results))
        self.assertEqual(len(self.panel.writes), 1)

    async def test_lost_answer_goes_to_review_and_the_retry_reuses_the_saved_targets(self) -> None:
        row = await self.ask(ON)
        self.panel.fail = httpx.ReadTimeout("lost")
        with self.assertRaises(EmergencyError):
            await self.approve(row.id)
        [saved] = await self.rows()
        self.assertEqual(saved.status, STATUS_REVIEW)
        self.panel.fail = None
        self.panel.info.update(used_traffic=11 * GB)  # the gift was applied and partly used meanwhile
        async with self.Session() as session:
            with self.assertRaises(EmergencyError):
                await reject_emergency(session, row.id, shop_id=None, actor="admin")
        done = await self.approve(row.id)
        self.assertEqual(done.status, STATUS_APPLIED)
        self.assertEqual(self.panel.writes[-1]["data_limit"], saved.target_data_limit, "same target, never twice")

    async def test_user_gone_from_the_panel_closes_the_request(self) -> None:
        row = await self.ask(ON)
        self.panel.fail = PasarGuardError("not found", status_code=404)
        done = await self.approve(row.id)
        self.assertEqual(done.status, STATUS_REJECTED)

    async def test_daily_cap_keeps_the_request_waiting(self) -> None:
        row = await self.ask(ON)
        async with self.Session() as session:
            session.add(ServiceEmergency(service_id=11, user_id=1, status=STATUS_APPLIED, gb=1, hours=1, applied_at=NOW))
            await session.commit()
        with self.assertRaisesRegex(EmergencyError, "سقف"):
            await self.approve(row.id, {**ON, "service_emergency_daily_cap": "1"})
        self.assertEqual((await self.rows())[0].status, STATUS_PENDING)
        self.assertEqual(self.panel.writes, [])

    async def test_another_shop_cannot_approve_or_reject(self) -> None:
        row = await self.ask(ON)
        with self.assertRaises(EmergencyError):
            await self.approve(row.id, shop_id=SHOP)
        async with self.Session() as session:
            with self.assertRaises(EmergencyError):
                await reject_emergency(session, row.id, shop_id=SHOP, actor="x")
        self.assertEqual((await self.rows())[0].status, STATUS_PENDING)
        async with self.Session() as session:
            count = await session.scalar(select(func.count()).select_from(ResellerSetting))
        self.assertEqual(count, 0)

    async def test_reject_turns_down_a_pending_request_and_frees_the_turn(self) -> None:
        row = await self.ask(ON)
        async with self.Session() as session:
            done = await reject_emergency(session, row.id, shop_id=None, actor="admin", note="بعداً")
        self.assertEqual((done.status, done.note), (STATUS_REJECTED, "بعداً"))
        self.assertEqual((await self.ask(ON)).status, STATUS_PENDING, "a rejected request does not use the turn")


class TargetAndPolicyTests(EmergencyCase):
    def test_unlimited_values_are_left_alone(self) -> None:
        targets = compute_targets({"expire": 0, "data_limit": 5 * GB, "used_traffic": 6 * GB}, gb=2, hours=3, now=NOW)
        self.assertEqual(targets, (None, 8 * GB))
        expired = int((NOW - timedelta(days=3)).timestamp())
        targets = compute_targets({"expire": expired, "data_limit": 0}, gb=2, hours=3, now=NOW)
        self.assertEqual(targets, (int(NOW.timestamp()) + 3 * 3600, None))
        with self.assertRaises(EmergencyError):
            compute_targets({"expire": 0, "data_limit": 0}, gb=1, hours=1, now=NOW)

    def test_broken_settings_read_as_safe_defaults(self) -> None:
        policy = emergency_policy({**ON, "service_emergency_gb": "999", "service_emergency_hours": "-1",
                                   "service_emergency_daily_cap": "abc"})
        self.assertEqual((policy.gb, policy.hours, policy.daily_cap), (1, 24, 20))
        self.assertFalse(emergency_policy(ON, shops_allowed=False).enabled)
        self.assertFalse(emergency_policy({}).enabled)



class EmergencyPlacementTests(unittest.TestCase):
    def test_settings_live_with_the_other_service_actions_on_web_and_bot(self) -> None:
        from app.bot.handlers import admin_settings, reseller_settings
        from app.bot.handlers.settings_labels import resolve_sub
        from app.services.users import PLATFORM_ONLY_SETTING_KEYS, keys_for_tab

        web = keys_for_tab("service_actions")
        self.assertIn("service_emergency_enabled", web)
        self.assertIn("service_emergency_shops", PLATFORM_ONLY_SETTING_KEYS, "only the Owner lets shops use it")
        _, owner = resolve_sub(admin_settings.SECTIONS, "access", "emergency")
        _, shop = resolve_sub(reseller_settings.SECTIONS, "access", "emergency")
        self.assertIn("service_emergency_shops", [f[0] for f in owner[2]])
        self.assertNotIn("service_emergency_shops", [f[0] for f in shop[2]])
        self.assertEqual(owner[2][0][0], "service_emergency_enabled", "the on/off switch comes first")

    def test_the_more_menu_shows_the_button_only_when_offered(self) -> None:
        from app.bot.nav_inline import ServiceCardOptions, service_more_keyboard

        def callbacks(**kw) -> list[str]:
            return [b.callback_data for row in service_more_keyboard(10, {}, options=ServiceCardOptions(**kw)).inline_keyboard for b in row]

        self.assertNotIn("svc:emg:10", callbacks())
        self.assertIn("svc:emg:10", callbacks(emergency=True))


class EmergencyPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # The sidebar cache outlives each test database and determines the waiting tab URL.
        invalidate_sidebar_counts()
        self.addCleanup(invalidate_sidebar_counts)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([BotUser(id=1, telegram_id=1001, referral_code="c1", full_name="<b>x</b>"),
                             Plan(id=1, name="m", price=1, duration_days=30, data_limit_gb=10)])
            await session.flush()
            session.add_all([
                UserService(id=10, bot_user_id=1, plan_id=1, pg_user_id=500, pg_username="a"),
                UserService(id=20, bot_user_id=1, plan_id=1, pg_user_id=600, pg_username="s", shop_id=5),
            ])
            await session.flush()
            session.add_all([ServiceEmergency(id=1, service_id=10, user_id=1, gb=1, hours=24),
                             ServiceEmergency(id=2, service_id=20, user_id=1, gb=1, hours=24, shop_id=5)])
            await session.commit()
        self.panel = FakePanel()
        for target, value in (("app.services.service_emergency.get_pg", MagicMock(return_value=self.panel)),
                              ("app.services.service_emergency.get_pg_for_reseller", AsyncMock(return_value=self.panel)),
                              ("app.api.emergency_pages.tell_customer", AsyncMock())):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def post(self, session_payload: dict, path: str, form: dict) -> httpx.Response:
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, headers=headers, data={**form, "csrf_token": "token"})

    async def status(self, emergency_id: int) -> str:
        async with self.Session() as session:
            return (await session.get(ServiceEmergency, emergency_id)).status

    async def test_owner_sees_only_platform_requests_escaped(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/emergency")
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/emergency/1/decide"', response.text)
        self.assertNotIn('action="/emergency/2/decide"', response.text)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", response.text)
        # The desk belongs to the «منتظر» tab of «مالی», shown open, next to the other finance tabs.
        self.assertRegex(response.text, r'class="active" href="/emergency" aria-current="page"[^>]*>(?:<[^>]+>)*منتظر')
        self.assertIn('href="/finance?tab=orders"', response.text)

    async def test_owner_approves_and_a_shop_cannot_touch_platform_requests(self) -> None:
        shop = {**SHOP_SESSION, "permissions": ["dashboard", "emergency_service"]}
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                                  .values(web_permissions="dashboard,emergency_service"))
            await session.commit()
        response = await self.post(shop, "/emergency/1/decide", {"action": "approve"})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.status(1), "pending")
        response = await self.post(OWNER_SESSION, "/emergency/1/decide", {"action": "approve"})
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual(await self.status(1), "applied")

    async def test_shop_without_the_permission_is_sent_home(self) -> None:
        shop = {**SHOP_SESSION, "permissions": ["dashboard"]}
        self.assertEqual((await self.call(shop, "GET", "/emergency")).headers["location"], "/home")
        response = await self.post(shop, "/emergency/2/decide", {"action": "reject"})
        self.assertEqual(response.headers["location"], "/home")
        self.assertEqual(await self.status(2), "pending")


class EmergencyMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        import importlib.util
        from pathlib import Path

        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        from tests.postgres_support import scoped_sync_engine

        path = Path(__file__).resolve().parents[1] / "alembic/versions/0153_service_emergencies.py"
        spec = importlib.util.spec_from_file_location("emergency_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE user_services (id INTEGER PRIMARY KEY)"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            indexes = {index["name"] for index in sa.inspect(conn).get_indexes("service_emergencies")}
            self.assertIn("uq_service_emergencies_open", indexes)
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("service_emergencies"))


class EmergencyMiniAppTests(EmergencyCase):
    async def client_for(self, user_id: int, ui: dict = ON):
        from fastapi import FastAPI

        from app.api.miniapp_emergency import register_miniapp_emergency

        async def get_db():
            async with self.Session() as session:
                yield session

        async def load_user(session, _request):
            return await session.get(BotUser, user_id)

        app = FastAPI()
        register_miniapp_emergency(app, get_db=get_db)
        self.alert = AsyncMock()
        for target, value in (
            ("app.api.miniapp_emergency.load_mini_user", load_user),
            ("app.api.miniapp_emergency._require_commerce_ready", AsyncMock()),
            ("app.api.miniapp_emergency._scope_ui", AsyncMock(return_value=ui)),
            ("app.api.miniapp_emergency._alert_staff", self.alert),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_offer_then_one_request_that_alerts_staff(self) -> None:
        client = await self.client_for(1)
        offer = await client.get("/api/mini/service/10/emergency")
        self.assertEqual(offer.json(), {"offered": True, "gb": 1, "hours": 24, "cooldown_days": 30, "price": 0})
        done = await client.post("/api/mini/service/10/emergency")
        self.assertEqual(done.json()["status"], "pending")
        self.alert.assert_awaited_once()
        again = await client.post("/api/mini/service/10/emergency")
        self.assertEqual(again.status_code, 400)
        self.assertEqual(len(await self.rows()), 1)

    async def test_another_customers_service_is_not_found_and_off_is_not_offered(self) -> None:
        other = await self.client_for(2)
        self.assertEqual((await other.get("/api/mini/service/10/emergency")).status_code, 404)
        self.assertEqual((await other.post("/api/mini/service/10/emergency")).status_code, 404)
        off = await self.client_for(1, ui={})
        self.assertEqual((await off.get("/api/mini/service/10/emergency")).json(), {"offered": False})
        self.assertEqual(await self.rows(), [])


PAID = {**ON, "service_emergency_price": "50000"}


class EmergencyPriceTests(EmergencyCase):
    async def set_wallet(self, amount: int) -> None:
        async with self.Session() as session:
            (await session.get(BotUser, 1)).wallet_balance = amount
            await session.commit()

    async def wallet(self) -> int:
        async with self.Session() as session:
            return int((await session.get(BotUser, 1)).wallet_balance)

    async def charges(self) -> list[int]:
        async with self.Session() as session:
            rows = await session.scalars(select(WalletTransaction.amount).where(WalletTransaction.user_id == 1)
                                         .order_by(WalletTransaction.id))
            return [int(a) for a in rows]

    async def test_a_customer_without_the_price_cannot_ask(self) -> None:
        await self.set_wallet(10_000)
        with self.assertRaisesRegex(EmergencyError, "کیف پول"):
            await self.ask(PAID)
        self.assertEqual(await self.rows(), [])

    async def test_approval_charges_once_with_the_claim(self) -> None:
        await self.set_wallet(80_000)
        row = await self.ask(PAID)
        await asyncio.gather(*(self.approve(row.id, PAID) for _ in range(3)), return_exceptions=True)
        self.assertEqual((await self.wallet(), await self.charges()), (30_000, [-50_000]))
        self.assertEqual(len(self.panel.writes), 1)

    async def test_a_shortfall_at_approval_keeps_the_request_pending_and_the_panel_untouched(self) -> None:
        await self.set_wallet(80_000)
        row = await self.ask(PAID)
        await self.set_wallet(1_000)  # spent meanwhile
        with self.assertRaisesRegex(EmergencyError, "کافی نیست"):
            await self.approve(row.id, PAID)
        self.assertEqual(((await self.rows())[0].status, self.panel.writes, await self.charges()), (STATUS_PENDING, [], []))

    async def test_a_user_gone_from_the_panel_gets_the_charge_back_once(self) -> None:
        await self.set_wallet(80_000)
        row = await self.ask(PAID)
        self.panel.fail = PasarGuardError("gone", status_code=404)
        await self.approve(row.id, PAID)
        self.assertEqual((await self.wallet(), await self.charges()), (80_000, [-50_000, 50_000]))
        with self.assertRaisesRegex(EmergencyError, "رد شده"):
            await self.approve(row.id, PAID)
        self.assertEqual(await self.charges(), [-50_000, 50_000], "nothing more after the refund")

    async def test_a_lost_answer_keeps_the_charge_for_the_retry(self) -> None:
        await self.set_wallet(80_000)
        row = await self.ask(PAID)
        self.panel.fail = httpx.ReadTimeout("lost")
        with self.assertRaises(EmergencyError):
            await self.approve(row.id, PAID)
        self.assertEqual(await self.charges(), [-50_000], "no blind refund when the panel may have applied it")
        self.panel.fail = None
        await self.approve(row.id, PAID)
        self.assertEqual(await self.charges(), [-50_000], "the retry is not charged again")
