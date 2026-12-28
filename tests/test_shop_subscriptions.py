"""«اشتراک‌ها» of a shop: managed in the web panel without the PasarGuard pages or a bot, and never beyond the shop."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from sqlalchemy import select, update

from app.db.models import BotUser, BotUserShop, Plan, ResellerProfile, ShopStaffAction, UserService
from app.services import pg_user_renewal
from app.services.bot_principal_identity import bot_pg_family_resolution_ok
from app.services.nav_areas import CUSTOMERS, panel_nav, settings_sections
from app.services.pg_user_renewal import RESET_DENIED, renew_pg_user
from app.services.pg_user_write import PgUserSaved
from app.services.service_import import ImportOutcome
from app.services.pg_user_list import PgUserQuery, read_user_page
from app.services.subscription_customers import customers_of, link_to_customer, linkable_usernames, panel_ids_of_customers
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_pg_role_page_access import PgRoleCase
from tests.test_service_import_assign import OTHER_SHOP, OWNER, REASON, SHOP, AssignCase

FULL_USERS = {"users": {"read": True, "create": True, "update": True, "delete": True, "reset_usage": True, "revoke_sub": True}}
ROLE = {**FULL_USERS, "groups": {"read": True, "read_simple": True}, "nodes": {"read": True}, "hosts": {"read": True}}
NEW_USER = {"username": "new_user", "mode": "custom", "data_limit_gb": "1", "duration_days": "30"}


class ClosedPagesTests(PgRoleCase):
    """The shop of the harness has no bot token; here its PasarGuard pages are closed as well."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.set_profile(allow_pg_panel_access=False, pg_login_allowed=False)
        self.panel = self.use_role(ROLE)
        patcher = patch("app.services.pg_user_write.assert_provision_create", AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def set_profile(self, **values: object) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(**values))

    async def test_the_shop_lists_and_creates_its_subscriptions(self) -> None:
        page = await self.get("/pg/users")
        self.assertEqual(page.status_code, 200)
        self.assertIn("user1", page.text)
        self.assertIn("اشتراک جدید", page.text)
        self.assertNotIn("کاربر پاسارگارد", page.text)
        answer = await self.post("/pg/users", NEW_USER)
        self.assertIn("ok=", answer.headers["location"], unquote(answer.headers["location"]))
        self.assertIn("create_user", self.panel.writes)

    async def test_every_other_panel_page_stays_closed(self) -> None:
        for path in ("/pg", "/pg/groups", "/pg/nodes", "/pg/hosts", "/pg/templates", "/pg/admins"):
            with self.subTest(path):
                answer = await self.get(path)
                self.assertEqual((answer.status_code, answer.headers["location"]), (303, "/home"))
        await self.post("/pg/groups", {"name": "g", "inbound_tags": "vless"})
        self.assertEqual(self.panel.writes, [])

    async def test_a_shop_without_the_right_to_customer_services_has_no_subscriptions(self) -> None:
        for permissions in ("dashboard,plans", ""):
            with self.subTest(permissions):
                await self.set_profile(web_permissions=permissions)
                self.assertEqual((await self.get("/pg/users")).status_code, 303)
                await self.post("/pg/users", NEW_USER)
        self.assertEqual(self.panel.writes, [])

    async def test_a_subscription_of_another_admin_is_out_of_reach(self) -> None:
        theirs = {"id": 1, "username": "user1", "status": "active", "admin": {"username": "someone-else"}}
        with patch.object(self.panel, "get_user_by_id", AsyncMock(return_value=theirs)):
            for action in ("edit", "disable", "reset", "revoke", "delete", "customer"):
                await self.post(f"/pg/users/1/{action}", {"reason": REASON, "data_limit_gb": "5", "customer": "106"})
        self.assertEqual(self.panel.writes, [])

    async def test_linking_needs_its_own_right(self) -> None:
        self.assertIn("ندارید", (await self.get("/pg/users/1/customer")).text)
        await self.set_profile(web_permissions="dashboard,customer_services,service_import_assign")
        self.assertIn("آیدی عددی", (await self.get("/pg/users/1/customer")).text)
        self.assertIn('data-modal-load="/pg/users/1/customer"', (await self.get("/pg/users")).text)


class BotMenuTests(unittest.TestCase):
    def test_a_closed_shop_has_no_panel_menu_in_the_bot(self) -> None:
        principal = SimpleNamespace(depth=1, status="active", id=4, parent_id=1)
        for blocked in (False, True):
            resolution = SimpleNamespace(principal=principal, staff={"pg_panel_blocked": blocked}, channel="reseller_l1", authz=None)
            self.assertIs(bot_pg_family_resolution_ok(resolution), not blocked)


class NavigationTests(unittest.TestCase):
    PEOPLE = {"role": "reseller", "bot_user_id": 5, "permissions": ["dashboard", "tickets", "shop_settings"]}

    @staticmethod
    def labels(staff: dict) -> list[str]:
        return [tab.label for tab in panel_nav(staff, {}, is_owner=False, path="/pg/users").customer_tabs]

    def test_the_subscriptions_are_a_tab_beside_the_customers(self) -> None:
        nav = panel_nav({**self.PEOPLE, "pg_permissions": ["pg_users"]}, {}, is_owner=False, path="/pg/users")
        self.assertEqual([tab.label for tab in nav.customer_tabs], ["کاربران", "اشتراک‌ها", "پشتیبانی"])
        self.assertEqual([area.key for area in nav.areas if area.active], [CUSTOMERS])
        self.assertTrue(nav.has_subscriptions)
        rows = [row.href for section in settings_sections(nav.areas) for row in section.rows]
        self.assertFalse([href for href in rows if href.startswith("/pg")], rows)

    def test_the_owner_keeps_them_in_the_panel_area(self) -> None:
        nav = panel_nav({"role": "admin", "permissions": ["dashboard"], "pg_permissions": ["pg_overview", "pg_users"]}, {},
                        is_owner=True, path="/pg/users")
        self.assertFalse(nav.has_subscriptions)
        self.assertTrue(nav.has_people)
        self.assertNotIn("/pg/users", [tab.href for tab in nav.customer_tabs])
        self.assertIn("/pg/users", [tab.href for tab in nav.pg_tabs])

    def test_without_that_page_there_is_no_tab(self) -> None:
        self.assertEqual(self.labels({**self.PEOPLE, "pg_permissions": []}), ["کاربران", "پشتیبانی"])

    def test_staff_of_the_panel_alone_keep_the_users_in_the_panel_area(self) -> None:
        nav = panel_nav({"role": "pg_staff", "permissions": [], "pg_permissions": ["pg_overview", "pg_users"]}, {},
                        is_owner=False, path="/pg/users")
        self.assertFalse(nav.has_subscriptions)
        self.assertEqual([tab.href for tab in nav.pg_tabs], ["/pg", "/pg/users"])


class CustomerNamesTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, 41, 42)
        async with self.Session() as session:
            session.add_all([BotUser(id=1, telegram_id=9001, referral_code="c1", full_name="علی"), Plan(id=1, name="پلن", price=1)])
            await session.flush()
            session.add_all([
                BotUserShop(bot_user_id=1, shop_id=41, color_tag="red"),
                UserService(bot_user_id=1, plan_id=1, pg_username="Ali_30", shop_id=41),
            ])
            await session.commit()

    async def names(self, staff: dict) -> dict:
        async with self.Session() as session:
            return await customers_of(session, staff, [{"username": "ali_30 "}, {"username": "free"}, {}])

    async def test_a_shop_reads_only_the_names_of_its_own_customers(self) -> None:
        shop = {"role": "reseller", "bot_user_id": 41, "permissions": ["dashboard"]}
        own = await self.names(shop)
        self.assertEqual([(key, found.name, found.is_own) for key, found in own.items()], [("ali_30", "علی", True)])
        self.assertIn("ریسک بالا", [mark.text for mark in own["ali_30"].marks])
        self.assertEqual(await self.names({**shop, "bot_user_id": 42}), {})
        self.assertEqual(await self.names({"role": "pg_staff"}), {})

    async def test_the_platform_reads_a_shops_customer_without_a_card_to_open(self) -> None:
        self.assertFalse((await self.names(OWNER))["ali_30"].is_own)

    async def add_services(self, *shops: int | None) -> None:
        async with self.Session() as session:
            session.add_all([UserService(bot_user_id=1, plan_id=1, pg_username=f"more_{n}", pg_user_id=70 + n, shop_id=shop)
                             for n, shop in enumerate(shops)])
            await session.commit()

    async def test_the_count_is_of_the_services_of_that_shop_alone(self) -> None:
        shop = {"role": "reseller", "bot_user_id": 41, "permissions": ["dashboard"]}
        await self.add_services(42, None)
        self.assertEqual((await self.names(shop))["ali_30"].count_text, "")
        await self.add_services(41, 41)
        self.assertEqual((await self.names(shop))["ali_30"].count_text, "۳ سرویس")
        self.assertEqual((await self.names(OWNER))["ali_30"].count_text, "۳ سرویس")

    async def test_a_name_finds_only_the_panel_users_of_the_own_shop(self) -> None:
        await self.add_services(41, 42, None)
        async with self.Session() as session:
            async def found(staff: dict, text: str) -> list[int]:
                return await panel_ids_of_customers(session, staff, text)

            shop = {"role": "reseller", "bot_user_id": 41, "permissions": ["dashboard"]}
            self.assertEqual(await found(shop, "علی"), [70])
            self.assertEqual(await found({**shop, "bot_user_id": 42}, "علی"), [71])
            self.assertEqual(await found(OWNER, "علی"), [72])
            self.assertEqual(await found(shop, "رضا"), [])
            self.assertEqual(await found(shop, "%"), [])
            self.assertEqual(await found({"role": "pg_staff"}, "علی"), [])


class NameSearchTests(unittest.IsolatedAsyncioTestCase):
    STAFF = {"role": "reseller", "pg_admin_username": "shop-admin"}

    async def search(self, text: str, answers: list[dict], ids: list[int]) -> tuple[list[dict], AsyncMock]:
        panel = AsyncMock()
        panel.get_users.side_effect = answers
        by_name = AsyncMock(return_value=ids)
        await read_user_page(panel, self.STAFF, PgUserQuery(q=text), 1, ids_by_name=by_name)
        return [call.kwargs for call in panel.get_users.await_args_list], by_name

    async def test_a_name_the_panel_does_not_know_is_looked_up_among_the_customers(self) -> None:
        asked, _ = await self.search("علی", [{"users": [], "total": 0}, {"users": [], "total": 0}], [7, 9])
        self.assertEqual((asked[1]["ids"], asked[1]["admin"]), ([7, 9], "shop-admin"))
        self.assertNotIn("search", asked[1])

    async def test_a_username_the_panel_finds_is_not_looked_up(self) -> None:
        found = {"users": [{"id": 1, "username": "ali", "admin": {"username": "shop-admin"}}], "total": 1}
        asked, by_name = await self.search("ali", [found], [7])
        self.assertEqual(len(asked), 1)
        by_name.assert_not_awaited()

    async def test_nobody_by_that_name_asks_the_panel_once(self) -> None:
        asked, _ = await self.search("علی", [{"users": [], "total": 0}], [])
        self.assertEqual(len(asked), 1)


class LinkTests(AssignCase):
    RECORD = {"id": 21, "username": "shop-one", "admin": {"username": "shop-admin"}}

    async def link(self, staff: dict, customer: str, record: dict | None = None):
        async with self.Session() as session:
            return await link_to_customer(
                session, staff, record or self.RECORD, customer=customer, reason=REASON, notify_customer=False
            )

    async def test_a_shop_links_its_subscription_to_its_customer_once(self) -> None:
        user, first = await self.link(SHOP, "106")
        self.assertEqual((user.id, first.outcome), (6, ImportOutcome.ADDED))
        await self.link(SHOP, "106")
        [row] = await self.rows()
        self.assertEqual((row.bot_user_id, row.shop_id, row.pg_user_id), (6, 5, 21))

    async def test_nobody_reaches_a_customer_or_a_subscription_of_another_shop(self) -> None:
        with self.assertRaises(ValueError):
            await self.link(SHOP, "110")  # a customer of shop 9
        with self.assertRaises(ValueError):
            await self.link(OTHER_SHOP, "110")  # shop 9's customer, shop 5's subscription
        with self.assertRaises(ValueError):
            await self.link(OWNER, "101")  # the platform does not take over a shop's subscription
        self.assertEqual(await self.rows(), [])

    async def test_a_subscription_of_one_customer_is_not_moved_to_another(self) -> None:
        await self.link(SHOP, "106")
        with self.assertRaises(ValueError):
            await self.link(SHOP, "107")
        [row] = await self.rows()
        self.assertEqual(row.bot_user_id, 6)

    async def test_without_the_right_nothing_is_linked(self) -> None:
        with self.assertRaises(PermissionError):
            await self.link({**SHOP, "permissions": ["customer_services"]}, "106")
        self.assertEqual(await self.rows(), [])

    async def test_the_button_is_offered_only_for_a_free_subscription_the_shop_may_link(self) -> None:
        records = [self.RECORD, {"id": 22, "username": "Taken", "admin": {"username": "shop-admin"}}]
        async with self.Session() as session:
            self.assertEqual(await linkable_usernames(session, SHOP, records, ["taken"]), {"shop-one"})
            self.assertEqual(await linkable_usernames(session, {**SHOP, "permissions": []}, records, []), frozenset())
            self.assertEqual(await linkable_usernames(session, OWNER, records, []), frozenset())


class RenewalTests(PostgresTestCase):
    STAFF = {"role": "reseller", "bot_user_id": 41, "username": "shop", "permissions": ["dashboard"],
             "pg_user_actions": {"update": True, "reset_usage": True}}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, 41)
        self.edit = AsyncMock(return_value=PgUserSaved("ali", 7, charged=""))
        self.reset = AsyncMock(return_value=({}, []))
        for name, mock in (("edit_pg_user", self.edit), ("reset_and_charges", self.reset),
                           ("assert_can_mutate_owned_users", AsyncMock())):
            patcher = patch.object(pg_user_renewal, name, mock)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def renew(self, form: dict, staff: dict | None = None):
        async with self.Session() as session:
            return await renew_pg_user(session, object(), staff or self.STAFF, {"id": 7, "username": "ali"}, form)

    async def logged(self) -> list[str]:
        return [row.action for row in await self.rows(ShopStaffAction)]

    async def rows(self, model: type) -> list:
        async with self.Session() as session:
            return list(await session.scalars(select(model)))

    async def test_the_usage_is_put_back_only_when_asked(self) -> None:
        self.assertFalse((await self.renew({})).is_reset)
        self.reset.assert_not_awaited()
        self.assertTrue((await self.renew({"reset_usage": "1"})).is_reset)
        self.reset.assert_awaited_once()
        self.assertEqual(await self.logged(), ["pg_user_reset_usage"])

    async def test_a_role_that_may_not_reset_changes_nothing(self) -> None:
        with self.assertRaisesRegex(ValueError, RESET_DENIED):
            await self.renew({"reset_usage": "1"}, {**self.STAFF, "pg_user_actions": {"update": True}})
        self.edit.assert_not_awaited()

    async def test_a_reset_that_failed_after_the_edit_is_told_apart_and_not_logged(self) -> None:
        self.reset.side_effect = httpx.ConnectError("10.0.0.7 down")
        renewed = await self.renew({"reset_usage": "1"})
        self.assertIn("ویرایش شد", renewed.message)
        self.assertTrue(renewed.reset_error)
        self.assertNotIn("10.0.0.7", renewed.reset_error)
        self.assertEqual(await self.logged(), [])


if __name__ == "__main__":
    unittest.main()
