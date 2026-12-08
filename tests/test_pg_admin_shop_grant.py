"""PasarGuard admins from the web panel: no owner-equivalent admin is created, web access or a shop needs an
active admin, and a shop needs a shop plan."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, select

from app.db.models import PgStaffAccess, ResellerProfile
from tests.test_pg_write_routes_authz import RecordingPanel
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

PANEL_ADMIN = "seller1"


class OwnerPanel(RecordingPanel):
    def __init__(self, admin: dict[str, Any]) -> None:
        super().__init__()
        self.admin = admin

    async def get_admin(self, _username: str) -> dict[str, Any]:
        return dict(self.admin)


class ShopGrantCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provision = AsyncMock(return_value=(None, None, "stop here"))
        self.convert = AsyncMock(return_value=(None, None, "stop here"))
        for target, value in (
            ("app.services.resellers.provision_existing_pg_admin", self.provision),
            ("app.services.resellers.convert_staff_to_reseller", self.convert),
            # Opening the admins page has its own tests; these are about the grant itself.
            ("app.services.authz.can_pg_page", lambda *_a, **_k: True),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def grant(self, admin: dict[str, Any], form: dict[str, str], *,
                    action: str = "web-access/reseller") -> dict[str, list[str]]:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        self.panel = OwnerPanel(admin)
        with patch("app.api.pg_pages.get_pg", return_value=self.panel), \
                patch("app.services.pasarguard.get_pg", return_value=self.panel):
            response = await self.client.post(
                f"/pg/admins/{PANEL_ADMIN}/{action}",
                headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
                data={"csrf_token": "token", "web_password": "Strong-PASS-12", **form},
            )
        self.assertEqual(response.status_code, 303)
        return parse_qs(urlsplit(response.headers["location"]).query)

    async def shop_count(self) -> int:
        async with self.engine.connect() as conn:
            return int(await conn.scalar(select(func.count()).select_from(ResellerProfile)))


class ShopGrantTests(ShopGrantCase):
    async def test_a_grant_without_a_shop_plan_is_refused(self) -> None:
        before = await self.shop_count()
        for plan in ("", "abc"):
            with self.subTest(plan=plan):
                self.assertIn("err", await self.grant({"username": PANEL_ADMIN}, {"plan_id": plan}))
        self.provision.assert_not_awaited()
        self.assertEqual(await self.shop_count(), before)

    async def test_a_disabled_panel_admin_gets_neither_a_shop_nor_web_access(self) -> None:
        for action in ("web-access/reseller", "web-access/staff"):
            with self.subTest(action=action):
                query = await self.grant({"username": PANEL_ADMIN, "is_disabled": True}, {"plan_id": "1"},
                                         action=action)
                self.assertIn("err", query)
                self.assertEqual(self.panel.writes, [])
        self.provision.assert_not_awaited()
        async with self.engine.connect() as conn:
            self.assertEqual(await conn.scalar(select(func.count()).select_from(PgStaffAccess)), 0)

    async def test_converting_staff_to_a_shop_without_a_plan_is_refused(self) -> None:
        self.assertIn("err", await self.grant({"username": PANEL_ADMIN}, {"plan_id": ""},
                                              action="convert-to-reseller"))
        self.convert.assert_not_awaited()

    async def test_an_active_admin_with_a_plan_is_provisioned_as_a_shop(self) -> None:
        await self.grant({"username": PANEL_ADMIN}, {"plan_id": "1"})
        self.provision.assert_awaited_once()
        self.assertEqual(self.provision.await_args.kwargs["pg_username"], PANEL_ADMIN)
        self.assertEqual(self.provision.await_args.kwargs["plan_id"], 1)


class ListedAdminPanel(OwnerPanel):
    async def get_admins(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(self.admin)]


class ShopGrantFormTests(ShopGrantCase):
    async def test_the_shop_grant_form_asks_for_a_shop_plan(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        panel = ListedAdminPanel({"username": PANEL_ADMIN, "is_sudo": False})
        with patch("app.api.pg_pages.get_pg", return_value=panel), \
                patch("app.services.pasarguard.get_pg", return_value=panel):
            page = await self.client.get("/pg/admins", headers={"cookie": cookie})
        self.assertEqual(page.status_code, 200)
        form = page.text.split(f'action="/pg/admins/{PANEL_ADMIN}/web-access/reseller"', 1)[1].split("</form>", 1)[0]
        self.assertRegex(form, r'<select name="plan_id" required')

    async def test_the_owners_own_panel_admin_has_no_row_actions(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        panel = ListedAdminPanel({"username": "owner", "is_sudo": True})
        with patch("app.api.pg_pages.get_pg", return_value=panel), \
                patch("app.services.pasarguard.get_pg", return_value=panel), \
                patch("app.services.pg_staff_access.load_web_admin", return_value={"username": "Owner"}):
            page = await self.client.get("/pg/admins", headers={"cookie": cookie})
        self.assertEqual(page.status_code, 200)
        self.assertIn("ادمین اصلی", page.text)
        for action in ("/pg/admins/owner/delete", "/pg/admins/owner/web-access", "data-modal-open=\"modal-staff-1\""):
            self.assertNotIn(action, page.text)


OWNER_ROLE = {"id": 1, "name": "owner-like", "is_owner": True}
LIMITED_ROLE = {"id": 2, "name": "limited", "is_owner": False}


class RolesPanel(ListedAdminPanel):
    async def get_admin_roles(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(OWNER_ROLE), dict(LIMITED_ROLE)]


class AdminCreateTests(ShopGrantCase):
    async def create(self, form: dict[str, str]) -> tuple[dict[str, list[str]], RolesPanel]:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        panel = RolesPanel({"username": PANEL_ADMIN})
        with patch("app.api.pg_pages.get_pg", return_value=panel), \
                patch("app.services.pasarguard.get_pg", return_value=panel):
            response = await self.client.post(
                "/pg/admins",
                headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
                data={"csrf_token": "token", "username": "newadmin", "password": "Strong-PASS-12", **form},
            )
        self.assertEqual(response.status_code, 303)
        return parse_qs(urlsplit(response.headers["location"]).query), panel

    async def test_an_owner_equivalent_role_or_sudo_is_refused(self) -> None:
        for form in ({"role_id": str(OWNER_ROLE["id"])}, {"is_sudo": "1"}):
            with self.subTest(form=form):
                query, panel = await self.create(form)
                self.assertIn("err", query)
                self.assertEqual(panel.writes, [])

    async def test_a_limited_role_is_created(self) -> None:
        _query, panel = await self.create({"role_id": str(LIMITED_ROLE["id"])})
        self.assertIn("create_admin", panel.writes)

    async def test_the_create_form_does_not_offer_owner_roles(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        panel = RolesPanel({"username": PANEL_ADMIN})
        with patch("app.api.pg_pages.get_pg", return_value=panel), \
                patch("app.services.pasarguard.get_pg", return_value=panel):
            page = await self.client.get("/pg/admins", headers={"cookie": cookie})
        roles = page.text.split('<select name="role_id">', 1)[1].split("</select>", 1)[0]
        self.assertIn(f'value="{LIMITED_ROLE["id"]}"', roles)
        self.assertNotIn(f'value="{OWNER_ROLE["id"]}"', roles)
