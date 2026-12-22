"""Every shop has its own PasarGuard admin, and its web login is that admin's name."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, PgStaffAccess, ResellerPlan, ResellerProfile
from app.services.resellers import provision_reseller
from app.services.shop_identity import (
    ISSUE_NO_PG_ADMIN,
    ISSUE_SPLIT_LOGIN,
    align_web_login,
    list_shop_identity_issues,
    relink_pg_admin,
)
from app.services.web_auth import hash_password
from tests.postgres_support import scoped_async_engine
from tests.pg_role_fakes import as_owner_account

PASSWORD = "AaBb12!@CdEf"
NEW_PASSWORD = "ZzYy34#$XwVu"


class FakePasarGuard:
    def __init__(self) -> None:
        self.admins: dict[str, dict] = {}
        self.create_admin = AsyncMock(side_effect=self._create)
        as_owner_account(self)

    async def _create(self, payload: dict) -> dict:
        self.admins[payload["username"]] = {"id": len(self.admins) + 1, "username": payload["username"]}
        return self.admins[payload["username"]]

    async def get_admin(self, username: str) -> dict:
        return dict(self.admins.get(username) or {})

    async def get_admin_gate(self, username: str) -> tuple[str, dict | None]:
        admin = self.admins.get(username)
        return ("ok", admin) if admin else ("missing", None)

    async def modify_admin(self, username: str, payload: dict) -> dict:
        return dict(self.admins.get(username) or {})


class ShopIdentityCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=11, referral_code="u1", role="reseller"),
                BotUser(id=2, telegram_id=22, referral_code="u2", role="reseller"),
                BotUser(id=3, telegram_id=33, referral_code="u3", role="user"),
            ])
            await session.commit()
        self.web_admin = patch(
            "app.services.shop_identity.load_web_admin", return_value={"username": "root"}
        )
        self.web_admin.start()

    async def asyncTearDown(self) -> None:
        self.web_admin.stop()
        await self.engine.dispose()

    async def add_shop(self, user_id: int, *, web: str | None, pg: str | None, active: bool = True) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(
                user_id=user_id, web_username=web, pg_admin_username=pg, is_active=active,
                web_password_hash=hash_password(PASSWORD),
            ))
            await session.commit()

    async def profile(self, user_id: int) -> ResellerProfile:
        async with self.Session() as session:
            return await session.scalar(
                select(ResellerProfile).where(ResellerProfile.user_id == user_id)
            )

    async def relink(self, user_id: int, name: str, *, creds: bool) -> None:
        async with self.Session() as session:
            profile = await session.scalar(
                select(ResellerProfile).where(ResellerProfile.user_id == user_id)
            )
            await relink_pg_admin(session, profile, name, has_new_credentials=creds)
            await session.commit()


class NewShopAlwaysGetsPanelAdminTests(ShopIdentityCase):
    async def test_a_package_saved_without_the_old_switch_still_creates_the_admin(self) -> None:
        async with self.Session() as session:
            session.add(ResellerPlan(
                id=1, name="legacy", plan_kind="subscription", billing_mode="fixed", duration_days=30,
                price=0, included_gb=10, included_users=5, pg_role_id=2, is_active=True,
                create_pg_admin=False,
            ))
            await session.commit()
        pg = FakePasarGuard()
        with patch("app.services.pasarguard.get_pg", return_value=pg), \
                patch("app.services.shop_usernames.load_web_admin", return_value={"username": "root"}), \
                patch("app.services.pg_admin_subscription.assert_new_admin_fits_owner_budget", AsyncMock()), \
                patch("app.services.billing_suspend._set_admin_enabled", AsyncMock()), \
                patch("app.services.resellers.get_reseller_pg_panel_base_url", AsyncMock(return_value="")):
            async with self.Session() as session:
                user = await session.get(BotUser, 3)
                plan = await session.get(ResellerPlan, 1)
                creds = await provision_reseller(session, user=user, plan=plan, panel_base_url="https://p")
        pg.create_admin.assert_awaited_once()
        self.assertEqual(creds["pg_username"], creds["web_username"])
        self.assertEqual((await self.profile(3)).pg_admin_username, creds["pg_username"])


class RelinkTests(ShopIdentityCase):
    async def test_emptying_the_panel_admin_is_refused(self) -> None:
        await self.add_shop(1, web="shop_a", pg="shop_a")
        with self.assertRaises(ValueError):
            await self.relink(1, "  ", creds=True)
        self.assertEqual((await self.profile(1)).pg_admin_username, "shop_a")

    async def test_another_admin_needs_its_credentials_in_the_same_save(self) -> None:
        await self.add_shop(1, web="shop_a", pg="shop_a")
        with self.assertRaises(ValueError):
            await self.relink(1, "shop_b", creds=False)
        self.assertEqual((await self.profile(1)).pg_admin_username, "shop_a")

    async def test_a_unified_login_follows_the_new_admin(self) -> None:
        await self.add_shop(1, web="shop_a", pg="shop_a")
        await self.relink(1, "Shop_B", creds=True)
        profile = await self.profile(1)
        self.assertEqual((profile.pg_admin_username, profile.web_username), ("Shop_B", "shop_b"))

    async def test_an_admin_of_another_shop_is_refused(self) -> None:
        await self.add_shop(1, web="shop_a", pg="shop_a")
        await self.add_shop(2, web="shop_b", pg="shop_b")
        with self.assertRaises(ValueError):
            await self.relink(1, "shop_b", creds=True)
        self.assertEqual((await self.profile(1)).pg_admin_username, "shop_a")

    async def test_a_shop_without_an_admin_can_be_linked_with_credentials(self) -> None:
        await self.add_shop(1, web="old_web", pg=None)
        await self.relink(1, "", creds=False)
        await self.relink(1, "shop_new", creds=True)
        profile = await self.profile(1)
        self.assertEqual((profile.pg_admin_username, profile.web_username), ("shop_new", "shop_new"))

    async def test_aligning_onto_a_login_another_account_uses_is_refused(self) -> None:
        await self.add_shop(1, web="old_web", pg="taken")
        async with self.Session() as session:
            session.add(PgStaffAccess(pg_username="x", web_username="taken", web_password_hash="h"))
            await session.commit()
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, (await self.profile(1)).id)
            with self.assertRaises(ValueError):
                await align_web_login(session, profile)


class IssueReportTests(ShopIdentityCase):
    async def test_lists_shops_without_an_admin_or_with_a_split_login_only(self) -> None:
        await self.add_shop(1, web="web_only", pg=None)
        await self.add_shop(2, web="old_web", pg="pg_name")
        await self.add_shop(3, web="same", pg="SAME")
        async with self.Session() as session:
            issues = await list_shop_identity_issues(session)
        self.assertEqual(
            [(i.user_id, i.issue) for i in issues], [(1, ISSUE_NO_PG_ADMIN), (2, ISSUE_SPLIT_LOGIN)]
        )

    async def test_inactive_shops_and_shops_without_a_web_login_are_not_listed(self) -> None:
        await self.add_shop(1, web="web_only", pg=None, active=False)
        await self.add_shop(2, web=None, pg="pg_only")
        async with self.Session() as session:
            self.assertEqual(await list_shop_identity_issues(session), [])


class SecurityPageTests(ShopIdentityCase):
    def client(self, staff: dict) -> httpx.AsyncClient:
        from app.api.security import register_security_pages

        app = FastAPI()

        async def require_staff(request: Request) -> dict:
            # The panel's own dependency also leaves the signed session payload on the request.
            request.state.session_payload = dict(staff)
            return staff

        async def get_db():
            async with self.Session() as session:
                yield session

        def render(_request, template: str, context: dict) -> HTMLResponse:
            self.rendered = context
            return HTMLResponse(template)

        signer = SimpleNamespace(dumps=lambda payload: "signed")
        register_security_pages(
            app, render=render, require_staff=require_staff, get_db=get_db,
            get_signer=lambda: signer, cookie_secure=lambda _request: False,
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def post(self, staff: dict, **form: str) -> httpx.Response:
        async def set_password(_session, profile, password, *, sync_pg=True):
            profile.web_password_hash = hash_password(password)

        with patch("app.api.security.apply_reseller_panel_password", side_effect=set_password):
            async with self.client(staff) as client:
                return await client.post("/security/credentials", data=form, follow_redirects=False)

    async def test_the_page_tells_a_shop_its_login_is_the_panel_admin(self) -> None:
        await self.add_shop(1, web="old_web", pg="pg_name")
        async with self.client({"role": "reseller", "bot_user_id": 1, "username": "old_web"}) as client:
            await client.get("/security")
        login = self.rendered["shop_login"]
        self.assertTrue(login.has_pg_admin)
        self.assertTrue(login.is_split)

    async def test_a_password_change_aligns_a_split_login_and_ignores_a_typed_username(self) -> None:
        await self.add_shop(1, web="old_web", pg="pg_name")
        response = await self.post(
            {"role": "reseller", "bot_user_id": 1, "username": "old_web"},
            old_username="old_web", current_password=PASSWORD,
            new_username="something_else", new_password=NEW_PASSWORD,
        )
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual((await self.profile(1)).web_username, "pg_name")

    async def test_a_shop_without_an_admin_still_chooses_its_login(self) -> None:
        await self.add_shop(1, web="old_web", pg=None)
        response = await self.post(
            {"role": "reseller", "bot_user_id": 1, "username": "old_web"},
            old_username="old_web", current_password=PASSWORD,
            new_username="New_Web", new_password=NEW_PASSWORD,
        )
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual((await self.profile(1)).web_username, "new_web")

    async def test_a_wrong_current_password_changes_nothing(self) -> None:
        await self.add_shop(1, web="old_web", pg="pg_name")
        response = await self.post(
            {"role": "reseller", "bot_user_id": 1, "username": "old_web"},
            old_username="old_web", current_password="wrong", new_password=NEW_PASSWORD,
        )
        self.assertIn("err=", response.headers["location"])
        self.assertEqual((await self.profile(1)).web_username, "old_web")


if __name__ == "__main__":
    unittest.main()
