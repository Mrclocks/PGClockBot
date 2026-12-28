"""Web pages for sub-representatives: what a representative, a sub-representative and the owner get."""

from __future__ import annotations

import html
import re
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.child_package_pages import register_child_package_pages
from app.api.representative_role_pages import register_representative_role_pages
from app.api.reseller_pages import register_reseller_pages
from app.api.reseller_subscription_pages import register_reseller_subscription_pages
from app.api.sub_representative_pages import register_sub_representative_pages
from app.db.models import BotUser, ChildPackage, OrgPrincipal, OrgPrincipalWebIdentity, PgAdminSubscription, ResellerProfile
from app.services.org_principals import attach_org_principal_fields, ensure_owner_principal, get_principal
from app.services.pasarguard import PasarGuardError
from app.services.representative_rights import attach_family_rights
from app.services.web_auth import verify_password_hash
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

PANEL_USERS = ("app.services.pasarguard", "app.services.child_packages", "app.services.representative_desk", "app.services.pg_panel_access",
               "app.api.representative_role_pages")

PLANS = "/resellers/child-plans"


class PagesCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        for name, gb in (("rep", 150), ("sub", 50), ("stranger", 200), ("foreign", 5)):
            self.panel.add(name, gb=gb)
        for module in PANEL_USERS:
            patcher = patch(f"{module}.get_pg", return_value=self.panel)
            patcher.start()
            self.addCleanup(patcher.stop)
        bot = patch("app.services.representative_login.platform_bot_username", return_value="main_bot")
        bot.start()
        self.addCleanup(bot.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200, can_create_children=True)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=50)
            self.stranger = await add_member(session, "stranger", gb=200)
            self.foreign = await add_member(session, "foreign", parent_id=self.stranger.principal_id, gb=5)
            await session.commit()

    async def staff(self, member: Member | None) -> dict:
        async with self.Session() as session:
            if member is None:
                owner = await ensure_owner_principal(session)
                base = {"role": "admin", "web_owner": True, "username": "owner", "permissions": [], "pg_is_owner": True}
                return attach_org_principal_fields(base, owner)
            principal = await get_principal(session, member.principal_id)
            base = {"role": "principal", "username": member.pg_username, "bot_user_id": member.shop_id, "permissions": ["dashboard"]}
            return await attach_family_rights(session, attach_org_principal_fields(base, principal))

    async def call(self, member: Member | None, method: str, path: str, **data: object) -> httpx.Response:
        from app.api.app import render

        staff = await self.staff(member)

        async def get_db():
            async with self.Session() as session:
                yield session

        async def require() -> dict:
            return staff

        async def require_admin() -> dict:
            from fastapi import HTTPException

            if not staff.get("web_owner"):
                raise HTTPException(403)
            return staff

        app = FastAPI()
        register_child_package_pages(app, render=render, require_staff=require, get_db=get_db)
        register_sub_representative_pages(app, render=render, require_staff=require, get_db=get_db)
        register_representative_role_pages(app, require_admin=require_admin, get_db=get_db)
        register_reseller_subscription_pages(app, render=render, require_staff=require, get_db=get_db)
        register_reseller_pages(app, render=render, require_admin=require_admin, get_db=get_db, require_staff=require)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, data=data or None)

    def card(self, member: Member) -> str:
        return f"/resellers/children/{member.principal_id}"

    def said(self, response: httpx.Response) -> str:
        self.assertEqual(response.status_code, 303)
        return unquote(response.headers["location"])


class RepresentativeTests(PagesCase):
    async def test_the_list_shows_only_its_own(self) -> None:
        page = (await self.call(self.parent, "GET", "/resellers")).text
        self.assertIn(self.card(self.child), page)
        self.assertNotIn("foreign", page)
        self.assertNotIn("stranger", page)
        self.assertIn('id="modal-sub-rep-create"', page)
        self.assertNotIn("pg_role_id", page)

    async def test_without_the_switch_there_is_no_create_form(self) -> None:
        page = await self.call(self.stranger, "GET", "/resellers")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('id="modal-sub-rep-create"', page.text)
        self.assertIn(self.card(self.foreign), page.text)

    async def test_creating_shows_the_login_once_and_stores_no_page(self) -> None:
        form = dict(username="new_shop", gb="20", users="", idempotency_key="a" * 32)
        response = await self.call(self.parent, "POST", "/resellers/children", **form)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        password = html.unescape(re.search(r'value="([^"]*)" id="rep-pass"', response.text).group(1))
        async with self.Session() as session:
            identity = await session.scalar(
                select(OrgPrincipalWebIdentity).where(OrgPrincipalWebIdentity.web_username == "new_shop")
            )
        self.assertTrue(verify_password_hash(password, identity.web_password_hash))
        self.assertIn("https://t.me/main_bot?start=", response.text)
        self.assertNotIn('id="rep-pg"', response.text, "the panel login is closed, so its address is not given")
        self.assertNotIn(html.escape(self.panel.admins["new_shop"]["password"]), response.text)
        again = await self.call(self.parent, "POST", "/resellers/children", **form)
        self.assertEqual(again.status_code, 303)
        self.assertNotIn(password, unquote(again.headers["location"]))
        self.assertEqual(self.panel.gb("new_shop"), 20)

    async def test_only_its_parent_gives_a_child_an_end_and_a_bad_number_changes_nothing(self) -> None:
        async def end() -> object:
            async with self.Session() as session:
                return await session.scalar(
                    select(PgAdminSubscription.expires_at).where(PgAdminSubscription.pg_username == "sub")
                )

        before = await end()
        for member, days in ((self.stranger, "10"), (self.child, "10"), (self.parent, "x"), (self.parent, "99999")):
            with self.subTest(member=member.pg_username, days=days):
                await self.call(member, "POST", f"{self.card(self.child)}/end", days=days)
                self.assertEqual(await end(), before)
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", f"{self.card(self.child)}/end", days="10")))
        self.assertIsNotNone(await end())
        await self.call(self.parent, "POST", f"{self.card(self.child)}/end", days="")
        self.assertIsNone(await end())

    async def test_permissions_are_the_parents_own_and_only_it_changes_them(self) -> None:
        async def saved() -> str | None:
            async with self.Session() as session:
                return (await session.get(ResellerProfile, self.child.profile_id)).web_permissions

        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).web_permissions = "dashboard,plans,tickets"
            await session.commit()
        page = (await self.call(self.parent, "GET", self.card(self.child))).text
        self.assertIn('name="perm_plans"', page)
        self.assertNotIn('name="perm_payments"', page)
        url, before = f"{self.card(self.child)}/permissions", await saved()
        for member, key in ((self.stranger, "perm_plans"), (self.child, "perm_plans"), (self.parent, "perm_payments")):
            with self.subTest(member=member.pg_username, key=key):
                await self.call(member, "POST", url, **{key: "1"})
                self.assertEqual(await saved(), before)
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", url, perm_plans="1")))
        self.assertEqual(await saved(), "dashboard,plans")

    async def test_ids_and_levels_in_the_form_change_nothing(self) -> None:
        await self.call(
            self.parent, "POST", "/resellers/children", username="new_shop", gb="5", idempotency_key="k" * 8,
            parent_id=self.stranger.principal_id, depth="1", shop_id="1", web_owner="1", role_id="1", pg_role_id="1",
        )
        async with self.Session() as session:
            made = await session.scalar(select(OrgPrincipal).where(OrgPrincipal.pg_username == "new_shop"))
        self.assertEqual((made.parent_id, made.depth), (self.parent.principal_id, 2))
        self.assertEqual(self.panel.admins["new_shop"]["role"]["id"], 5)

    async def test_bad_numbers_come_back_as_a_message(self) -> None:
        for gb in ("x", "-5", "1.5", "nan", "9" * 30, ""):
            with self.subTest(gb=gb):
                said = self.said(await self.call(
                    self.parent, "POST", "/resellers/children", username="new_shop", gb=gb, idempotency_key="k" * 8
                ))
                self.assertIn("err=", said)
                self.assertIn("err=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/share", gb=gb)))
        self.assertEqual(self.panel.gb("sub"), 50)

    async def test_the_card_edits_and_takes_back_the_share(self) -> None:
        card = await self.call(self.parent, "GET", self.card(self.child))
        self.assertIn('value="50"', card.text)
        self.assertIn("take-back", card.text)
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/share", gb="80", users="")))
        self.assertEqual((self.panel.gb("sub"), self.panel.gb("rep")), (80, 120))
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/take-back")))
        self.assertGreater(self.panel.gb("rep"), 150)

    async def test_the_create_form_offers_the_parents_groups_and_makes_the_limit(self) -> None:
        form = await self.call(self.parent, "GET", "/resellers/children/new")
        self.assertIn("تانل", form.text)
        self.assertEqual(form.text.count('name="group"'), 2)
        base = dict(username="new_shop", gb="20", idempotency_key="a" * 32, groups_shown="1")
        self.assertIn("err=", self.said(await self.call(self.parent, "POST", "/resellers/children", **base)))
        self.assertNotIn("new_shop", self.panel.admins)
        made = await self.call(self.parent, "POST", "/resellers/children", **base, group="1")
        self.assertEqual(made.status_code, 200)
        self.assertEqual(self.panel.allowed("new_shop"), [1])

    async def test_only_who_may_create_gets_the_form(self) -> None:
        for member in (self.stranger, self.child, None):
            self.assertEqual((await self.call(member, "GET", "/resellers/children/new")).status_code, 403)

    async def test_the_card_changes_the_groups_for_the_parent_and_the_owner(self) -> None:
        for member, group in ((self.parent, "1"), (None, "2")):
            self.assertIn('name="group"', (await self.call(member, "GET", self.card(self.child))).text)
            said = self.said(await self.call(member, "POST", self.card(self.child) + "/groups", groups_shown="1", group=group))
            self.assertIn("ok=", said)
            self.assertEqual(self.panel.allowed("sub"), [int(group)])
        for bad in ({}, {"groups_shown": "1"}, {"groups_shown": "1", "group": "99"}, {"groups_shown": "1", "group": "x"}):
            self.assertIn("err=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/groups", **bad)))
        self.assertEqual(self.panel.allowed("sub"), [2])

    async def test_hostile_group_names_are_escaped(self) -> None:
        self.panel.groups[1] = "<script>x</script>"
        for path in ("/resellers/children/new", self.card(self.child)):
            self.assertNotIn("<script>x</script>", (await self.call(self.parent, "GET", path)).text)

    async def test_a_silent_panel_still_opens_the_card(self) -> None:
        self.panel.unreadable.add("rep")
        self.assertEqual((await self.call(self.parent, "GET", self.card(self.child))).status_code, 200)

    async def test_switching_off_and_on(self) -> None:
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/disable")))
        self.assertIn(self.card(self.child) + "/enable", (await self.call(self.parent, "GET", self.card(self.child))).text)
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/enable")))
        self.assertEqual((await self.call(self.parent, "POST", self.card(self.child) + "/explode")).status_code, 404)

    async def test_deleting_needs_a_reason_and_says_what_was_handed_over(self) -> None:
        with patch("app.services.resellers.assert_platform_may_delete_pg_admins", AsyncMock()):
            self.assertIn("err=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/delete", reason="x")))
            self.assertIn("sub", self.panel.admins)
            self.assertIn("ok=", self.said(await self.call(self.parent, "POST", self.card(self.child) + "/delete", reason="not needed")))
        self.assertNotIn("sub", self.panel.admins)
        self.assertEqual(self.panel.gb("rep"), 200)
        self.assertNotIn(self.card(self.child), (await self.call(self.parent, "GET", "/resellers")).text)

    async def test_hostile_names_are_escaped(self) -> None:
        from app.db.models import BotUser

        async with self.Session() as session:
            (await session.get(BotUser, self.child.shop_id)).full_name = '"><script>x</script>'
            await session.commit()
        for path in ("/resellers", self.card(self.child)):
            self.assertNotIn("<script>x</script>", (await self.call(self.parent, "GET", path)).text)


class PackageTests(PagesCase):
    async def package(self, **changes: object) -> int:
        self.said(await self.call(self.parent, "POST", PLANS, **{
            "name": "نقره‌ای", "gb": "20", "users": "0", "duration_days": "30", "price": "1000",
            "groups_shown": "1", "group": "1", **changes,
        }))
        async with self.Session() as session:
            return int(await session.scalar(select(func.max(ChildPackage.id))))

    async def test_a_package_is_made_listed_changed_and_removed(self) -> None:
        package = await self.package(name="<b>x</b>")
        page = (await self.call(self.parent, "GET", PLANS)).text
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)
        self.assertNotIn("<b>x</b>", page)
        form = await self.call(self.parent, "GET", f"{PLANS}/{package}")
        self.assertIn('value="20"', form.text)
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", f"{PLANS}/{package}", name="طلایی", gb="30")))
        self.assertIn("خاموش", self.said(await self.call(self.parent, "POST", f"{PLANS}/{package}/toggle")))
        async with self.Session() as session:
            row = await session.get(ChildPackage, package)
            self.assertEqual((row.name, row.gb, row.is_active), ("طلایی", 30, False))
        self.assertIn("طلایی", self.said(await self.call(self.parent, "POST", f"{PLANS}/{package}/delete")))

    async def test_bad_values_come_back_as_a_message(self) -> None:
        for wrong in ({"gb": "0"}, {"gb": "1.5"}, {"price": "-1"}, {"name": ""}):
            values = {"name": "الف", "gb": "5", **wrong}
            self.assertIn("err=", self.said(await self.call(self.parent, "POST", PLANS, **values)))
        self.assertIn("err=", self.said(await self.call(self.parent, "POST", PLANS, name="الف", gb="5", groups_shown="1")))

    async def test_others_reach_no_package(self) -> None:
        package = await self.package()
        for path in ("", "/toggle", "/delete"):
            answer = await self.call(self.stranger, "POST", f"{PLANS}/{package}{path}", name="x", gb="1")
            self.assertIn("err=", self.said(answer))
        self.assertEqual((await self.call(self.stranger, "GET", f"{PLANS}/{package}")).status_code, 404)
        for member in (self.child, None):
            self.assertEqual((await self.call(member, "GET", PLANS)).status_code, 403)
            self.assertEqual((await self.call(member, "POST", PLANS, name="x", gb="1")).status_code, 403)

    async def test_the_place_in_the_bot_is_saved_and_kept_when_a_form_does_not_ask_it(self) -> None:
        package = await self.package(sort_order="7")
        await self.call(self.parent, "POST", f"{PLANS}/{package}", name="الف", gb="5")
        async with self.Session() as session:
            self.assertEqual((await session.get(ChildPackage, package)).sort_order, 7)
        for wrong in ("-1", "x", "100001"):
            self.assertIn("err=", self.said(await self.call(self.parent, "POST", f"{PLANS}/{package}", name="الف", gb="5", sort_order=wrong)))

    async def test_chosen_packages_change_together_and_a_held_one_stays(self) -> None:
        first, held = await self.package(), await self.package(name="دوم")
        async with self.Session() as session:
            sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "sub"))
            sub.child_package_id = held
            await session.commit()

        async def states() -> dict[int, bool]:
            async with self.Session() as session:
                return {row.id: row.is_active for row in await session.scalars(select(ChildPackage))}

        both = {"ids": [str(first), str(held)]}
        self.assertIn("err=", self.said(await self.call(self.stranger, "POST", f"{PLANS}/bulk-action", action="toggle", **both)))
        self.assertEqual((await self.call(self.child, "POST", f"{PLANS}/bulk-action", action="toggle", **both)).status_code, 403)
        self.assertEqual(await states(), {first: True, held: True})
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", f"{PLANS}/bulk-action", action="toggle", **both)))
        self.assertEqual(await states(), {first: False, held: False})
        said = self.said(await self.call(self.parent, "POST", f"{PLANS}/bulk-action", action="delete", **both))
        self.assertIn("۱ پلن حذف شد · ۱ پلن نه", said)
        self.assertEqual(await states(), {held: False})
        for form in ({"action": "drop", **both}, {"action": "delete"}):
            self.assertIn("err=", self.said(await self.call(self.parent, "POST", f"{PLANS}/bulk-action", **form)))

    async def test_it_is_a_tab_of_the_plans_only_for_whoever_may_open_them(self) -> None:
        self.assertNotIn("plans-kinds", (await self.call(self.parent, "GET", PLANS)).text)
        staff = await self.staff(self.parent)
        with patch.object(self, "staff", AsyncMock(return_value=staff | {"permissions": ["dashboard", "plans"]})):
            page = (await self.call(self.parent, "GET", PLANS)).text
        self.assertIn(f'<a href="{PLANS}" class="active" aria-current="page">', page)
        self.assertIn('href="/plans?tab=packs"', page)

    async def test_a_sub_representative_is_made_with_a_package_and_renewed(self) -> None:
        package = await self.package()
        self.assertIn(f'<option value="{package}">', (await self.call(self.parent, "GET", "/resellers/children/new")).text)
        made = await self.call(
            self.parent, "POST", "/resellers/children", username="fresh", idempotency_key="k" * 32, package_id=str(package),
        )
        self.assertEqual(made.status_code, 200, made.headers.get("location"))
        async with self.Session() as session:
            child = await session.scalar(select(OrgPrincipal.id).where(OrgPrincipal.pg_username == "fresh"))
        card = await self.call(self.parent, "GET", f"/resellers/children/{child}")
        self.assertIn("نقره‌ای", card.text)
        renew = {"package_id": str(package), "generation": "1"}
        self.assertIn("ok=", self.said(await self.call(self.parent, "POST", f"/resellers/children/{child}/renew", **renew)))
        self.assertIn("err=", self.said(await self.call(self.parent, "POST", f"/resellers/children/{child}/renew", **renew)))
        foreign = await self.call(self.stranger, "POST", f"/resellers/children/{child}/renew", **renew)
        self.assertEqual(foreign.status_code, 403)

    async def test_volume_for_this_period_is_saved_apart(self) -> None:
        answer = await self.call(self.parent, "POST", self.card(self.child) + "/share", gb="50", users="0", period_gb="15")
        self.assertIn("ok=", self.said(answer))
        async with self.Session() as session:
            sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "sub"))
            self.assertEqual((sub.base_gb, sub.carried_gb), (50, 15))


class IsolationTests(PagesCase):
    async def test_nobody_reaches_another_family(self) -> None:
        for member in (self.stranger, self.child):
            self.assertIn((await self.call(member, "GET", self.card(self.child))).status_code, (403, 404))
            for action in ("share", "groups", "take-back", "login", "disable", "enable", "delete"):
                with self.subTest(member=member.pg_username, action=action):
                    response = await self.call(member, "POST", f"{self.card(self.child)}/{action}", gb="1", groups_shown="1", group="1", reason="not needed")
                    self.assertEqual(response.status_code, 403)
        self.assertEqual((self.panel.gb("sub"), self.panel.admins["sub"]["password"]), (50, ""))

    async def test_a_sub_representative_has_no_representatives_page(self) -> None:
        self.assertEqual((await self.call(self.child, "GET", "/resellers")).status_code, 403)
        response = await self.call(
            self.child, "POST", "/resellers/children", username="new_shop", gb="1", idempotency_key="k" * 8
        )
        self.assertEqual(response.status_code, 403)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(OrgPrincipal).where(OrgPrincipal.depth == 2)), 2)

    async def test_only_the_owner_changes_roles(self) -> None:
        for path in ("/resellers/roles/safe", "/resellers/roles/5/make-safe"):
            self.assertEqual((await self.call(self.parent, "POST", path)).status_code, 403)

    async def test_the_owner_does_not_create_a_sub_representative_here(self) -> None:
        response = await self.call(None, "POST", "/resellers/children", username="new_shop", gb="1", idempotency_key="k" * 8)
        self.assertEqual(response.status_code, 403)


class OwnerTests(PagesCase):
    async def test_risky_roles_and_missing_volumes_are_shown_with_their_fix(self) -> None:
        self.panel.roles[5]["permissions"] = {"admins": {"create": True}}
        async with self.Session() as session:
            sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "foreign"))
            sub.base_gb = 0
            await session.commit()
        with patch("app.api.representative_list_page.get_pg", return_value=self.panel):
            page = await self.call(None, "GET", "/resellers")
        self.assertEqual(page.status_code, 200)
        self.assertIn("/resellers/roles/5/make-safe", page.text)
        self.assertIn(self.card(self.foreign), page.text)
        self.assertNotIn('id="modal-sub-rep-create"', page.text)

    async def test_the_list_shows_a_turned_off_child_and_no_made_up_telegram_id(self) -> None:
        async with self.Session() as session:
            (await session.get(OrgPrincipal, self.foreign.principal_id)).status = "disabled"
            await session.commit()
            telegram_id = (await session.get(BotUser, self.foreign.shop_id)).telegram_id
        with patch("app.api.representative_list_page.get_pg", return_value=self.panel):
            page = await self.call(None, "GET", "/resellers")
        self.assertEqual(page.text.count('<span class="badge neutral">غیرفعال</span>'), 1)
        self.assertNotIn(f">{telegram_id}<", page.text)
        self.assertIn("بدون تلگرام", page.text)

    async def test_the_owner_list_still_renders_while_the_panel_or_a_warning_fails(self) -> None:
        async def database_error(session: AsyncSession, *_args: object) -> list:
            await session.execute(text("SELECT * FROM no_such_table"))
            return []

        silent = AsyncMock(side_effect=PasarGuardError("timeout"))
        for name, broken in (
            ("panel", patch.object(self.panel, "get_admins", silent)),
            ("warning", patch("app.api.representative_list_page.risky_roles", database_error)),
        ):
            with self.subTest(name), broken, patch("app.api.representative_list_page.get_pg", return_value=self.panel):
                page = await self.call(None, "GET", "/resellers")
                self.assertEqual(page.status_code, 200)
                self.assertIn("stranger", page.text)

    async def test_the_owner_sets_the_volume_of_any_sub_representative(self) -> None:
        self.assertIn("ok=", self.said(await self.call(None, "POST", self.card(self.foreign) + "/share", gb="9")))
        self.assertEqual(self.panel.gb("foreign"), 9)

    async def test_the_role_is_fixed_and_the_ready_one_added(self) -> None:
        self.panel.roles[5]["permissions"] = {"admins": {"create": True}}
        self.assertIn("ok=", self.said(await self.call(None, "POST", "/resellers/roles/5/make-safe")))
        self.assertEqual(self.panel.roles[5]["permissions"], {})
        added = await self.call(None, "POST", "/resellers/roles/safe")
        self.assertIn("ok=", self.said(added))
        self.assertTrue(added.headers["location"].startswith("/resellers/settings?"), "back to the page of the button")
        self.panel.modify_admin_role = AsyncMock(side_effect=RuntimeError("secret detail"))
        self.panel.roles[5]["permissions"] = {"admins": {"create": True}}
        self.assertNotIn("secret", self.said(await self.call(None, "POST", "/resellers/roles/5/make-safe")))


class OwnShareTests(PagesCase):
    async def test_a_sub_representative_sees_its_share_and_no_purchase(self) -> None:
        page = await self.call(self.child, "GET", "/my-subscription")
        self.assertEqual(page.status_code, 200)
        self.assertIn("سهم شما", page.text)
        self.assertNotIn("/my-subscription/renew", page.text)

    async def test_it_cannot_renew_or_buy_by_hand(self) -> None:
        response = await self.call(self.child, "POST", "/my-subscription/renew", plan_id="1", generation="0")
        self.assertEqual(response.status_code, 403)

    async def test_old_price_list_links_land_on_the_list(self) -> None:
        self.assertEqual(self.said(await self.call(self.parent, "GET", "/resellers/children-pricing")), "/resellers")
