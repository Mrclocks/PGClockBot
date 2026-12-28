"""«تمدید» of one subscription: a new period once, within the shop's reach, and «رو به پایان» over every user."""

from __future__ import annotations

import time
import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from sqlalchemy import select

from app.db.models import BotUser, CustomerNotice, Plan, ShopStaffAction, UserService
from app.services import pg_user_quick_renewal as quick
from app.services import pg_user_write
from app.services.pasarguard import PasarGuardError
from app.services.pg_user_edit import IS_OFF, NO_END, NOT_STARTED, renewal_refusal
from app.services.pg_user_ending import SCAN_PAGE, SCAN_PAGES, ending_users
from app.services.pg_user_list import PgUserQuery, parse_pg_user_query, read_user_page
from app.services.provision_gate import ProvisionError
from app.services.shop_manual_adjust import new_request_key
from app.services.staff_action_claims import UnknownOutcome
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_pg_role_page_access import SHOP_USER, PgRoleCase

DAY = 86400
GB = 1024**3


def moment(days: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class QuickRenewalTests(PostgresTestCase):
    STAFF = {"role": "reseller", "bot_user_id": 41, "username": "shop", "permissions": ["dashboard"],
             "pg_user_actions": {"update": True, "reset_usage": True}}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, 41, 42)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=9001, referral_code="c1", full_name="علی"),
                Plan(id=1, name="ماهانه", price=1, duration_days=30, data_limit_gb=50, owner_reseller_id=41),
                Plan(id=2, name="بی‌پایان", price=1, duration_days=0, data_limit_gb=None, owner_reseller_id=41),
                Plan(id=3, name="دیگری", price=1, duration_days=30, data_limit_gb=50, owner_reseller_id=42),
                Plan(id=4, name="خاموش", price=1, duration_days=30, data_limit_gb=50, owner_reseller_id=41, is_active=False),
                Plan(id=5, name="قالبی", price=1, duration_days=30, data_limit_gb=50, owner_reseller_id=41, pg_template_id=9),
            ])
            await session.flush()
            session.add(UserService(bot_user_id=1, plan_id=1, pg_username="ali", pg_user_id=7, shop_id=41))
            await session.commit()
        self.current = {"id": 7, "username": "ali", "status": "active", "expire": moment(4), "data_limit": 20 * GB}
        self.client = SimpleNamespace(modify_user_by_id=AsyncMock(return_value={}))
        self.reset = AsyncMock(return_value=([], ""))
        self.gate = AsyncMock()
        for target, mock in ((quick, ("reset_after_edit", self.reset)), (pg_user_write, ("assert_provision_modify", self.gate)),
                             (pg_user_write, ("charge_staff_edit", AsyncMock(return_value=[]))),
                             (pg_user_write, ("hold_staff_edit", AsyncMock(return_value=None))),
                             (pg_user_write, ("finish_staff_edit", AsyncMock()))):
            patcher = patch.object(target, *mock)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def renew(self, staff: dict | None = None, **form: str):
        sent = {"request_key": new_request_key(), "seen_end": quick.seen_end(self.current), "days": "30", **form}
        async with self.Session() as session:
            return await quick.renew_quickly(session, self.client, staff or self.STAFF, self.current, sent)

    async def rows(self, model: type) -> list:
        async with self.Session() as session:
            return list(await session.scalars(select(model)))

    def written(self) -> dict:
        self.client.modify_user_by_id.assert_awaited_once()
        return self.client.modify_user_by_id.await_args.args[1]

    def days_written(self) -> float:
        return (datetime.fromisoformat(self.written()["expire"].replace("Z", "+00:00")).timestamp() - time.time()) / DAY

    async def test_the_new_days_start_now_and_only_the_time_is_written(self) -> None:
        renewed = await self.renew()
        self.assertAlmostEqual(self.days_written(), 30, places=2)
        self.assertEqual(set(self.written()), {"expire", "status"})
        self.reset.assert_awaited_once()
        self.assertIn("ali تا", renewed.message)

    async def test_the_days_that_are_left_are_added_when_kept(self) -> None:
        await self.renew(keep_days="1")
        self.assertAlmostEqual(self.days_written(), 34, places=2)

    async def test_an_expired_subscription_starts_now_and_is_switched_on(self) -> None:
        self.current |= {"status": "expired", "expire": moment(-10)}
        await self.renew(keep_days="1")
        self.assertAlmostEqual(self.days_written(), 30, places=2)
        self.assertEqual(self.written()["status"], "active")

    async def test_a_plan_gives_its_volume_and_its_days(self) -> None:
        await self.renew(by="plan", plan_id="1")
        self.assertEqual(self.written()["data_limit"], 50 * GB)
        self.assertAlmostEqual(self.days_written(), 30, places=2)

    async def test_a_plan_without_limits_gives_no_limits(self) -> None:
        await self.renew(by="plan", plan_id="2", keep_days="1")
        self.assertEqual((self.written()["data_limit"], self.written()["expire"]), (0, 0))

    async def test_only_the_shops_own_offered_plans_can_be_chosen(self) -> None:
        async with self.Session() as session:
            self.assertEqual([plan.id for plan in await quick.renewal_plans(session, self.STAFF)], [1, 2])
        for plan_id in ("3", "4", "5", "99", "", "1x"):
            with self.subTest(plan_id), self.assertRaisesRegex(ValueError, quick.PICK_PLAN):
                await self.renew(by="plan", plan_id=plan_id)
        self.client.modify_user_by_id.assert_not_awaited()

    async def test_a_period_out_of_range_is_refused(self) -> None:
        for days in ("0", "", "-3", "1e9", "99999999", "x"):
            with self.subTest(days), self.assertRaises(ValueError):
                await self.renew(days=days)
        self.client.modify_user_by_id.assert_not_awaited()

    async def test_the_same_window_renews_once(self) -> None:
        key = new_request_key()
        self.assertIsNotNone(await self.renew(request_key=key, keep_days="1", notify="1"))
        self.current["expire"] = moment(34)  # what the panel answers after the first click
        self.assertIsNone(await self.renew(request_key=key, keep_days="1", notify="1", seen_end="1"))
        self.client.modify_user_by_id.assert_awaited_once()
        self.reset.assert_awaited_once()
        self.assertEqual([(row.action, row.target_id, row.shop_id) for row in await self.rows(ShopStaffAction)],
                         [("pg_user_renew", 7, 41)])
        self.assertEqual(len(await self.rows(CustomerNotice)), 1)

    async def test_another_window_that_saw_the_old_date_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, quick.HAS_CHANGED):
            await self.renew(seen_end="1700000000")
        self.client.modify_user_by_id.assert_not_awaited()
        self.assertEqual(await self.rows(ShopStaffAction), [])

    async def test_a_refused_limit_is_said_and_can_be_tried_again(self) -> None:
        key = new_request_key()
        self.gate.side_effect = ProvisionError("سقف حجم پر است")
        with self.assertRaisesRegex(ValueError, "سقف حجم پر است"):
            await self.renew(request_key=key)
        self.gate.side_effect = None
        self.assertIsNotNone(await self.renew(request_key=key))

    async def test_a_silent_panel_is_not_asked_again_by_the_same_window(self) -> None:
        key = new_request_key()
        for failure in (httpx.ReadTimeout("10.0.0.7"), PasarGuardError("10.0.0.7 down", status_code=502)):
            self.client.modify_user_by_id.side_effect = failure
            with self.subTest(failure), self.assertRaises(UnknownOutcome) as caught:
                await self.renew(request_key=key)
            self.assertNotIn("10.0.0.7", str(caught.exception))
            self.assertIsNone(await self.renew(request_key=key))
            key = new_request_key()
        self.reset.assert_not_awaited()
        self.assertEqual(await self.rows(CustomerNotice), [])

    async def test_a_reset_that_failed_is_told_apart(self) -> None:
        self.reset.return_value = ([], "پاسارگارد پاسخ نداد")
        renewed = await self.renew()
        self.assertIn("تمدید شد", renewed.message)
        self.assertEqual(renewed.error, "پاسارگارد پاسخ نداد")

    async def test_a_role_without_reset_gives_time_alone_and_one_without_edit_nothing(self) -> None:
        await self.renew({**self.STAFF, "pg_user_actions": {"update": True}})
        self.reset.assert_not_awaited()
        self.client.modify_user_by_id.reset_mock()
        with self.assertRaises(ValueError):
            await self.renew({**self.STAFF, "pg_user_actions": {}})
        self.client.modify_user_by_id.assert_not_awaited()

    async def test_another_shop_tells_nobody(self) -> None:
        await self.renew({**self.STAFF, "bot_user_id": 42}, notify="1")
        self.assertEqual(await self.rows(CustomerNotice), [])

    def test_what_has_no_running_period_is_not_renewed(self) -> None:
        for change, words in (({"status": "disabled"}, IS_OFF), ({"status": "on_hold"}, NOT_STARTED), ({"expire": None}, NO_END)):
            self.assertEqual(renewal_refusal({**self.current, **change}), words)
        for status in ("active", "expired", "limited"):
            self.assertEqual(renewal_refusal({**self.current, "status": status}), "")


class RenewWindowTests(PgRoleCase):
    ROLE = {"users": {"read": True, "update": True, "reset_usage": True}}

    def use_user(self, permissions: dict, **values: object) -> dict:
        self.use_role(permissions)
        user = {**SHOP_USER, "expire": moment(3), "used_traffic": 5, "data_limit": GB, **values}
        for name, answer in (("get_user_by_id", user), ("get_users", {"users": [user], "total": 1})):
            patcher = patch.object(self.panel, name, AsyncMock(return_value=answer))
            patcher.start()
            self.addCleanup(patcher.stop)
        return user

    async def test_the_window_offers_the_days_and_keeps_what_is_left(self) -> None:
        self.use_user(self.ROLE)
        self.assertIn('data-modal-load="/pg/users/1/renew"', (await self.get("/pg/users")).text)
        window = (await self.get("/pg/users/1/renew")).text
        for days in quick.DAY_CHOICES:
            self.assertIn(f'data-value="{days}"', window)
        self.assertIn('name="keep_days"', window)
        self.assertNotIn('name="notify"', window)  # nobody in the bot has it

    async def test_an_empty_box_of_days_does_not_stop_a_renewal_by_plan_in_the_browser(self) -> None:
        self.use_user(self.ROLE)
        [box] = re.findall(r'<input name="days"[^>]*>', (await self.get("/pg/users/1/renew")).text)
        for limit in (" required", " min=", " max="):
            self.assertNotIn(limit, box)

    async def test_a_subscription_that_is_off_says_so(self) -> None:
        self.use_user(self.ROLE, status="disabled")
        self.assertNotIn("/pg/users/1/renew", (await self.get("/pg/users")).text)
        self.assertIn(IS_OFF, (await self.get("/pg/users/1/renew")).text)

    async def test_a_role_that_may_not_edit_neither_sees_nor_renews(self) -> None:
        user = self.use_user({"users": {"read": True}})
        self.assertNotIn("/pg/users/1/renew", (await self.get("/pg/users")).text)
        self.assertNotIn("<form", (await self.get("/pg/users/1/renew")).text)
        await self.post("/pg/users/1/renew", {"days": "30", "request_key": new_request_key(), "seen_end": quick.seen_end(user)})
        self.assertEqual(self.panel.writes, [])

    async def test_the_subscription_of_another_admin_is_out_of_reach(self) -> None:
        user = self.use_user(self.ROLE, admin={"username": "someone-else"})
        self.assertNotIn("<form", (await self.get("/pg/users/1/renew")).text)
        answer = await self.post(
            "/pg/users/1/renew", {"days": "30", "request_key": new_request_key(), "seen_end": quick.seen_end(user)}
        )
        self.assertIn("در دسترس شما نیست", unquote(answer.headers["location"]))
        self.assertEqual(self.panel.writes, [])

    async def test_a_window_without_its_key_changes_nothing(self) -> None:
        user = self.use_user(self.ROLE)
        answer = await self.post("/pg/users/1/renew", {"days": "30", "seen_end": quick.seen_end(user)})
        self.assertIn("err=", answer.headers["location"])
        self.assertEqual(self.panel.writes, [])


class EndingTests(unittest.IsolatedAsyncioTestCase):
    STAFF = {"role": "reseller", "pg_admin_username": "shop-admin"}

    @staticmethod
    def users(*days: float | None, admin: str = "shop-admin") -> list[dict]:
        return [{"id": n + 1, "username": f"u{n}", "status": "active", "admin": {"username": admin},
                 "expire": None if left is None else moment(left)} for n, left in enumerate(days)]

    async def scan(self, users: list[dict]) -> tuple[list[str], int]:
        async def answer(offset: int, limit: int) -> dict:
            return {"users": users[offset:offset + limit], "total": len(users)}

        ask = AsyncMock(side_effect=answer)
        return [user["username"] for user in await ending_users(ask)], ask.await_count

    async def test_only_what_ends_within_the_days_is_found_the_soonest_first(self) -> None:
        self.assertEqual((await self.scan(self.users(1, 3, 6.9, 7.1, 30, None)))[0], ["u0", "u1", "u2"])

    async def test_users_without_an_end_do_not_hide_the_others(self) -> None:
        found, asked = await self.scan(self.users(*[None] * SCAN_PAGE, 2, *[40] * SCAN_PAGE))
        self.assertEqual((found, asked), ([f"u{SCAN_PAGE}"], 2))

    async def test_reading_stops_at_the_first_page_past_the_days(self) -> None:
        for later in (30, None):
            with self.subTest(later):
                self.assertEqual(await self.scan(self.users(1, *[later] * SCAN_PAGE * 3)), (["u0"], 1))

    async def test_a_panel_that_cannot_order_is_still_read_through(self) -> None:
        found, asked = await self.scan(self.users(*[40, 30] * (SCAN_PAGE // 2), 5, 2))
        self.assertEqual((found, asked), ([f"u{SCAN_PAGE + 1}", f"u{SCAN_PAGE}"], 2))

    async def test_a_huge_list_is_read_up_to_a_bound(self) -> None:
        with self.assertLogs("app.services.pg_user_ending", "WARNING"):
            self.assertEqual((await self.scan(self.users(*[None] * SCAN_PAGE * (SCAN_PAGES + 2))))[1], SCAN_PAGES)

    async def test_the_page_asks_for_the_shops_active_users_and_cuts_them_itself(self) -> None:
        panel = AsyncMock()
        panel.get_users.return_value = {"users": self.users(*[2] * 60), "total": 60}
        query = parse_pg_user_query({"status": "ending", "sort": "u"}, self.STAFF)
        second = await read_user_page(panel, self.STAFF, query, 2)
        sent = panel.get_users.await_args.kwargs
        self.assertEqual((sent["status"], sent["admin"], sent["sort"]), ("active", "shop-admin", "expire"))
        self.assertEqual((len(second.users), second.pager["total"], second.pager["has_next"]), (10, 60, False))

    async def test_users_of_another_admin_never_get_in(self) -> None:
        panel = AsyncMock()
        panel.get_users.return_value = {"users": self.users(1, 2, admin="rival"), "total": 2}
        page = await read_user_page(panel, self.STAFF, PgUserQuery(status="ending"), 1)
        self.assertEqual((page.users, page.pager["total"]), ([], 0))


if __name__ == "__main__":
    unittest.main()
