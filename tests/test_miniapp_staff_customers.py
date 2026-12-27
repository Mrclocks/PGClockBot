"""Customers and services in the Mini App: whose they are, who may change them, and that nothing happens twice."""

from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_staff_customers import register_miniapp_staff_customers
from app.api.miniapp_staff_finance import register_miniapp_staff_finance
from app.api.miniapp_staff_office import register_miniapp_staff_office
from app.api.miniapp_staff_store import register_miniapp_staff_store
from app.db.models import (
    Base,
    BotUser,
    BotUserShop,
    Order,
    Payment,
    Plan,
    ResellerProfile,
    ShopStaffAction,
    ShopWallet,
    UserService,
    WalletTransaction,
)
from app.services.miniapp_shop import SHOP_ROUTES
from app.services.org_principals import ensure_owner_principal
from app.services.pasarguard import PasarGuardError
from tests.postgres_support import scoped_async_engine

ADMIN, OWNER, PLAIN_OWNER, OTHER_OWNER = 1, 3, 4, 7
CUSTOMER, PLATFORM_CUSTOMER, OTHER_CUSTOMER = 11, 12, 13
ALL_RIGHTS = '["dashboard","customer_services","wallet_adjust","loyalty_adjust","customers_block","accounts_disable",' \
    '"services_disable","orders","payments","payment_void","plans","gift_codes","catalog_discounts","broadcast","shop_settings"]'
KEY = "a" * 32
PLAN_CHANGE = {"plan_id": 50, "way": "renew", "payment": "free", "amount": 100_000, "reason": "a gift", "key": KEY}


class MiniAppStaffCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.caller = OWNER
        self.launched = int(time.time())
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.Session()
        await self._seed()
        self.panel_rights = {"create": True, "update": True, "reset_usage": True}
        self.patches = [
            patch("app.api.miniapp_staff_access.load_mini_user", AsyncMock(side_effect=self._caller)),
            patch("app.services.bot_principal_identity._admin_ids_set", return_value=frozenset({901})),
            patch("app.services.miniapp_auth.is_bot_platform_admin", side_effect=lambda user: user.role == "admin"),
            patch("app.services.miniapp_customer_services.panel_staff", AsyncMock(side_effect=self._panel_staff)),
            patch("app.services.miniapp_plans.panel_staff", AsyncMock(side_effect=self._panel_staff)),
            patch("app.services.shop_wallet_adjust.schedule_wallet_notice", create=True),
            patch("app.services.miniapp_customer_actions.schedule_wallet_notice"),
            patch("app.services.account_block.notify_account_edit", AsyncMock()),
        ]
        for item in self.patches:
            item.start()
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_miniapp_staff_customers(app, get_db=get_db)
        register_miniapp_staff_finance(app, get_db=get_db)
        register_miniapp_staff_office(app, get_db=get_db)
        register_miniapp_staff_store(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        for item in reversed(self.patches):
            item.stop()
        await self.session.close()
        await self.engine.dispose()

    async def _seed(self) -> None:
        def person(user_id: int, role: str = "user", shop: int | None = None, **extra) -> BotUser:
            return BotUser(id=user_id, telegram_id=900 + user_id, referral_code=f"r{user_id}", role=role, reseller_id=shop, **extra)

        self.session.add_all([
            person(ADMIN, "admin"), person(OWNER, "reseller"), person(PLAIN_OWNER, "reseller"), person(OTHER_OWNER, "reseller"),
        ])
        await self.session.flush()
        await ensure_owner_principal(self.session)
        self.session.add_all([
            ResellerProfile(user_id=OWNER, web_permissions=ALL_RIGHTS, is_active=True),
            ResellerProfile(user_id=PLAIN_OWNER, web_permissions='["dashboard"]', is_active=True),
            ResellerProfile(user_id=OTHER_OWNER, web_permissions=ALL_RIGHTS, is_active=True),
            person(CUSTOMER, shop=OWNER, full_name="<b>Sara</b>"),
            person(PLATFORM_CUSTOMER, full_name="Platform person", wallet_balance=5_000),
            person(OTHER_CUSTOMER, shop=OTHER_OWNER, full_name="Other person"),
        ])
        await self.session.flush()
        self.session.add_all([
            BotUserShop(bot_user_id=CUSTOMER, shop_id=OWNER), BotUserShop(bot_user_id=OTHER_CUSTOMER, shop_id=OTHER_OWNER),
            Plan(id=50, name="Month", price=100_000, duration_days=30, data_limit_gb=30, owner_reseller_id=OWNER, is_active=True),
        ])
        await self.session.flush()
        self.session.add_all([
            UserService(id=70, bot_user_id=CUSTOMER, plan_id=50, pg_user_id=700, pg_username="sara_1", shop_id=OWNER),
            UserService(id=71, bot_user_id=OTHER_CUSTOMER, pg_user_id=701, pg_username="other_1", shop_id=OTHER_OWNER),
            Order(id=20, user_id=CUSTOMER, plan_id=50, amount=100_000, status="delivered", reseller_id=OWNER, payment_method="card"),
            Order(id=21, user_id=OTHER_CUSTOMER, amount=90_000, status="delivered", reseller_id=OTHER_OWNER, payment_method="card"),
            Order(id=22, user_id=PLATFORM_CUSTOMER, amount=80_000, status="pending", payment_method="card"),
        ])
        await self.session.flush()
        self.session.add_all([
            Payment(id=30, user_id=CUSTOMER, order_id=20, amount=100_000, status="approved", method="card"),
            Payment(id=31, user_id=OTHER_CUSTOMER, order_id=21, amount=90_000, status="approved", method="card"),
        ])
        await self.session.commit()

    async def _caller(self, session, _request) -> BotUser:
        return await session.get(BotUser, self.caller)

    async def _panel_staff(self, session, who) -> dict:
        from app.services.miniapp_staff_actor import desk_staff

        return {**await desk_staff(session, who), "pg_user_actions": self.panel_rights}

    def _headers(self) -> dict[str, str]:
        return {"X-Telegram-Init-Data": f"auth_date={self.launched}&hash=checked-elsewhere"}

    async def get(self, path: str) -> httpx.Response:
        return await self.client.get(f"/api/mini/staff/{path}", headers=self._headers())

    async def post(self, path: str, **body) -> httpx.Response:
        return await self.client.post(f"/api/mini/staff/{path}", json=body, headers=self._headers())

    async def ids(self, path: str) -> list[int]:
        response = await self.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        return [item["id"] for item in response.json()["items"]]

    async def count(self, model, *where) -> int:
        return int(await self.session.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    async def purse(self) -> int:
        return int(await self.session.scalar(
            select(ShopWallet.balance).where(ShopWallet.user_id == CUSTOMER, ShopWallet.reseller_id == OWNER)
        ) or 0)


class ScopeTests(MiniAppStaffCase):
    async def test_each_shop_lists_its_own_people_orders_and_payments(self) -> None:
        expected = {OWNER: ([CUSTOMER], [20], [30]), OTHER_OWNER: ([OTHER_CUSTOMER], [21], [31])}
        for caller, (people, orders, payments) in expected.items():
            self.caller = caller
            with self.subTest(caller=caller):
                self.assertEqual(await self.ids("customers"), people)
                self.assertEqual(await self.ids("orders"), orders)
                self.assertEqual(await self.ids("payments"), payments)
        self.caller = ADMIN
        self.assertIn(PLATFORM_CUSTOMER, await self.ids("customers"))
        self.assertNotIn(CUSTOMER, await self.ids("customers"))
        self.assertEqual(await self.ids("orders"), [22])

    async def test_another_shops_records_read_as_missing_and_stay_unchanged(self) -> None:
        purse = {"amount": "2000", "mode": "credit", "reason": "a mistake", "key": KEY}
        with patch("app.services.miniapp_customer_services.quick_renew_user", AsyncMock()) as renew:
            for caller in (OTHER_OWNER, ADMIN):
                self.caller = caller
                with self.subTest(caller=caller):
                    for path in (f"customers/{CUSTOMER}", "services/70", "services/70/plans"):
                        self.assertEqual((await self.get(path)).status_code, 404, path)
                    self.assertEqual((await self.post(f"customers/{CUSTOMER}/wallet", **purse)).status_code, 404)
                    self.assertEqual((await self.post(f"customers/{CUSTOMER}/block", on=True, reason="spam here")).status_code, 404)
                    self.assertEqual((await self.post("services/70/renew", reason="a gift", key=KEY)).status_code, 404)
                    self.assertEqual((await self.post("services/70/plan", **PLAN_CHANGE)).status_code, 404)
                    self.assertIn((await self.post("payments/30/void", reason="wrong one")).status_code, (400, 404))
        renew.assert_not_awaited()
        self.assertEqual(await self.purse(), 0)
        self.assertEqual((await self.session.get(Payment, 30)).status, "approved")
        self.assertEqual(await self.count(ShopStaffAction), 0)

    async def test_a_customer_is_not_staff(self) -> None:
        self.caller = CUSTOMER
        for path in ("customers", f"customers/{CUSTOMER}", "services/70", "services/70/plans", "orders", "payments", "report", "assignable-plans"):
            with self.subTest(path=path):
                self.assertEqual((await self.get(path)).status_code, 403)

    async def test_every_staff_route_is_open_to_a_shops_own_mini_app(self) -> None:
        app = FastAPI()
        register_miniapp_staff_customers(app, get_db=lambda: None)
        register_miniapp_staff_finance(app, get_db=lambda: None)
        paths = {route.path for route in app.routes if route.path.startswith("/api/mini/")}
        self.assertEqual(paths - SHOP_ROUTES, set())


class PermissionTests(MiniAppStaffCase):
    async def test_a_shop_without_the_permissions_sees_people_and_changes_nothing(self) -> None:
        profile = await self.session.scalar(select(BotUserShop).where(BotUserShop.bot_user_id == CUSTOMER))
        self.session.add(BotUserShop(bot_user_id=CUSTOMER, shop_id=PLAIN_OWNER))
        await self.session.commit()
        self.assertIsNotNone(profile)
        self.caller = PLAIN_OWNER
        card = (await self.get(f"customers/{CUSTOMER}")).json()
        self.assertTrue(card["rights"]["message"])
        self.assertEqual([name for name, allowed in card["rights"].items() if allowed], ["message"])
        self.assertEqual(card["services"], [])
        tries = {
            "wallet": {"amount": "2000", "mode": "credit", "reason": "a gift", "key": KEY},
            "points": {"amount": "20", "mode": "credit", "reason": "a gift", "key": KEY},
            "block": {"on": True, "reason": "a reason"}, "hold": {"on": True, "reason": "a reason"},
            "services": {"plan_id": 50, "key": KEY},
        }
        for path, body in tries.items():
            with self.subTest(path=path):
                self.assertEqual((await self.post(f"customers/{CUSTOMER}/{path}", **body)).status_code, 403)
        for path in ("orders", "payments", "report", "services/70/plans"):
            self.assertEqual((await self.get(path)).status_code, 403)
        self.assertEqual((await self.post("services/70/plan", **PLAN_CHANGE)).status_code, 403)
        self.assertEqual((await self.post("payments/30/void", reason="wrong one")).status_code, 403)

    async def test_changes_need_a_window_opened_lately_and_reading_does_not(self) -> None:
        self.launched = int(time.time()) - 2 * 3600
        self.assertEqual((await self.get("customers")).status_code, 200)
        answer = await self.post(f"customers/{CUSTOMER}/wallet", amount="2000", mode="credit", reason="a gift", key=KEY)
        self.assertEqual((answer.status_code, answer.headers["X-Mini-Error"]), (403, "stale_launch"))
        self.assertEqual(await self.purse(), 0)


class PurseTests(MiniAppStaffCase):
    async def test_the_same_window_credits_once_even_when_sent_twice_at_the_same_time(self) -> None:
        body = {"amount": "20000", "mode": "credit", "reason": "paid by hand", "key": KEY}
        answers = await asyncio.gather(*(self.post(f"customers/{CUSTOMER}/wallet", **body) for _ in range(3)))
        self.assertEqual([answer.status_code for answer in answers], [200, 200, 200], [a.text for a in answers])
        self.assertEqual(await self.purse(), 20_000)
        record = (await self.session.scalars(select(ShopStaffAction))).one()
        self.assertEqual((record.shop_id, record.actor_user_id, record.amount, record.reason), (OWNER, OWNER, 20_000, "paid by hand"))

    async def test_a_reason_and_a_sane_amount_are_required(self) -> None:
        for change in ({"reason": ""}, {"amount": "10"}, {"amount": "-5000"}, {"amount": "1e6"}, {"key": "short"}):
            body = {"amount": "20000", "mode": "credit", "reason": "paid by hand", "key": KEY, **change}
            with self.subTest(change=change):
                self.assertEqual((await self.post(f"customers/{CUSTOMER}/wallet", **body)).status_code, 400)
        taken = await self.post(f"customers/{CUSTOMER}/wallet", amount="20000", mode="debit", reason="a mistake", key=KEY)
        self.assertEqual(taken.status_code, 400)
        self.assertEqual(await self.purse(), 0)

    async def test_the_platform_changes_its_own_purse_once_and_writes_who_did_it(self) -> None:
        self.caller = ADMIN
        body = {"amount": "3000", "mode": "debit", "reason": "returned", "key": KEY}
        for _ in range(2):
            answer = await self.post(f"customers/{PLATFORM_CUSTOMER}/wallet", **body)
            self.assertEqual((answer.status_code, answer.json()), (200, {"balance": 2_000}))
        self.assertEqual(await self.count(WalletTransaction), 1)
        record = (await self.session.scalars(select(ShopStaffAction))).one()
        self.assertEqual((record.action, record.actor_user_id, record.shop_id), ("wallet_debit", ADMIN, None))


class AccessTests(MiniAppStaffCase):
    async def test_a_shop_blocks_in_itself_only_and_the_platform_blocks_the_account(self) -> None:
        path = f"customers/{CUSTOMER}/block"
        self.assertEqual((await self.post(path, on=True, reason="")).status_code, 400)
        self.assertEqual((await self.post(path, on=True, reason="spam here")).json(), {"changed": True})
        self.assertEqual((await self.post(path, on=True, reason="spam here")).json(), {"changed": False})
        self.assertFalse((await self.session.get(BotUser, CUSTOMER)).is_blocked)
        self.assertTrue((await self.get(f"customers/{CUSTOMER}")).json()["state"]["blocked"])

        self.caller = ADMIN
        self.assertEqual((await self.post(f"customers/{PLATFORM_CUSTOMER}/block", on=True, reason="spam here")).json(), {"changed": True})
        self.assertTrue(await self.session.scalar(select(BotUser.is_blocked).where(BotUser.id == PLATFORM_CUSTOMER)))
        self.assertEqual((await self.post(f"customers/{ADMIN}/block", on=True, reason="spam here")).status_code, 400)

    async def test_one_message_per_window_and_a_closed_chat_can_be_tried_again(self) -> None:
        from aiogram.exceptions import TelegramForbiddenError

        send = AsyncMock(side_effect=[TelegramForbiddenError(method=SimpleNamespace(), message="blocked"), None])
        with patch("app.services.miniapp_customer_actions.send_staff_dm", send):
            first = await self.post(f"customers/{CUSTOMER}/message", text="hello", key=KEY)
            self.assertEqual(first.status_code, 400)
            self.assertEqual((await self.post(f"customers/{CUSTOMER}/message", text="hello", key=KEY)).json(), {"changed": True})
            self.assertEqual((await self.post(f"customers/{CUSTOMER}/message", text="hello", key=KEY)).json(), {"changed": False})
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.await_args.kwargs["shop_id"], OWNER)

    async def test_a_new_customer_belongs_to_the_shop_that_adds_them_and_is_added_once(self) -> None:
        body = {"telegram_id": "123456789", "full_name": "New one"}
        made = await self.post("customers", **body)
        self.assertEqual(made.status_code, 200, made.text)
        self.assertEqual((await self.session.get(BotUser, made.json()["id"])).reseller_id, OWNER)
        self.assertEqual((await self.post("customers", **body)).status_code, 400)


class ServiceTests(MiniAppStaffCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.notify = AsyncMock()
        for target, mock in (
            ("notify_customers", self.notify),
            ("service_snapshot", AsyncMock(return_value=SimpleNamespace(pg={"status": "active", "data_limit": 100, "used_traffic": 40, "expire": 0}))),
        ):
            patcher = patch(f"app.services.miniapp_customer_services.{target}", mock)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _renew(self, **kw):
        return patch("app.services.miniapp_customer_services.quick_renew_user", AsyncMock(**kw))

    async def test_the_window_shows_usage_and_what_the_viewer_may_do(self) -> None:
        view = (await self.get("services/70")).json()
        self.assertEqual((view["traffic_pct"], view["plan_name"], view["customer"]["id"]), (40, "Month", CUSTOMER))
        self.assertEqual(view["rights"], {"renew": True, "change": True, "plan": True, "hold": True, "release": False})
        self.assertNotIn("subscription_token", view)
        self.panel_rights = {}
        self.assertEqual((await self.get("services/70")).json()["rights"], {"renew": False, "change": False, "plan": False, "hold": True, "release": False})
        with self._renew() as renew:
            self.assertEqual((await self.post("services/70/renew", reason="a gift", key=KEY)).status_code, 403)
        renew.assert_not_awaited()

    async def test_a_renewal_runs_once_per_window_and_tells_the_customer_once(self) -> None:
        with self._renew() as renew:
            answers = [await self.post("services/70/renew", reason="paid by hand", key=KEY) for _ in range(2)]
        self.assertEqual([answer.json() for answer in answers], [{"changed": True}, {"changed": False}])
        self.assertEqual((renew.await_count, self.notify.await_count), (1, 1))

    async def test_a_lost_answer_is_not_repeated_and_a_refusal_can_be_tried_again(self) -> None:
        with self._renew(side_effect=httpx.ReadTimeout("late")) as renew:
            answer = await self.post("services/70/renew", reason="paid by hand", key=KEY)
            self.assertEqual((answer.status_code, answer.headers.get("X-Mini-Error")), (502, "unknown_outcome"))
            self.assertEqual((await self.post("services/70/renew", reason="paid by hand", key=KEY)).json(), {"changed": False})
        self.assertEqual(renew.await_count, 1)
        refused = "b" * 32
        with self._renew(side_effect=[PasarGuardError("no", status_code=422), None]) as renew:
            self.assertEqual((await self.post("services/70/renew", reason="paid by hand", key=refused)).status_code, 400)
            self.assertEqual((await self.post("services/70/renew", reason="paid by hand", key=refused)).json(), {"changed": True})
        self.notify.assert_awaited_once()

    async def test_the_days_and_gigabytes_that_are_left_move_by_a_checked_amount(self) -> None:
        with patch("app.services.miniapp_customer_services.admin_extend_service", AsyncMock()) as extend:
            for wrong in ({"days": "-3"}, {"days": "0"}, {"gigabytes": "nan"}, {"days": "x"}):
                answer = await self.post("services/70/left", mode="credit", reason="a gift", key=KEY, **wrong)
                self.assertEqual(answer.status_code, 400, wrong)
            extend.assert_not_awaited()
            done = await self.post("services/70/left", mode="debit", days="۳", gigabytes="1.5", reason="a gift", key=KEY)
        self.assertEqual(done.json(), {"changed": True})
        self.assertEqual((extend.await_args.kwargs["extra_days"], extend.await_args.kwargs["extra_gb"]), (-3, -1.5))

    async def test_a_plan_of_another_shop_cannot_be_given(self) -> None:
        self.session.add(Plan(id=60, name="Foreign", price=1, duration_days=30, owner_reseller_id=OTHER_OWNER, is_active=True))
        await self.session.commit()
        self.assertEqual(await self.ids("assignable-plans"), [50])
        with patch("app.services.miniapp_customer_services.admin_provision_service", AsyncMock()) as provision:
            self.assertEqual((await self.post(f"customers/{CUSTOMER}/services", plan_id=60, key=KEY)).status_code, 400)
            provision.assert_not_awaited()
            for changed in (True, False):
                self.assertEqual((await self.post(f"customers/{CUSTOMER}/services", plan_id=50, key=KEY)).json(), {"changed": changed})
        self.assertEqual((provision.await_count, provision.await_args.kwargs["shop_id"]), (1, OWNER))


if __name__ == "__main__":
    unittest.main()
