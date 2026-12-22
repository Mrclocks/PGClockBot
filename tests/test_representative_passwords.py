"""A representative changes its own password on the security page, at both levels."""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from app.api.security import register_security_pages
from app.db.models import OrgPrincipal, OrgPrincipalWebIdentity, ResellerProfile
from app.services.pasarguard import PasarGuardError
from app.services.principal_web_identity import password_version
from app.services.representative_passwords import set_own_admin_password
from app.services.secret_box import decrypt_secret
from app.services.web_auth import verify_password_hash
from tests.postgres_support import PostgresTestCase
from tests.representative_family import NEW_PASSWORD, PASSWORD, Member, add_member


class RepresentativePasswordTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.parent = await add_member(session, "rep_one")
            self.child = await add_member(session, "sub_one", parent_id=self.parent.principal_id)
            await session.commit()
        self.own, self.owner = AsyncMock(), AsyncMock()
        self.cookies: list[dict] = []

    def _client(self, member: Member) -> httpx.AsyncClient:
        staff = {
            "role": "principal", "username": member.pg_username, "web_identity_id": member.identity_id,
            "org_principal_id": member.principal_id,
        }
        app = FastAPI()

        async def require_staff(request: Request) -> dict:
            request.state.session_payload = dict(staff)
            return staff

        async def get_db() -> AsyncIterator:
            async with self.Session() as session:
                yield session

        register_security_pages(
            app, render=lambda *_a: HTMLResponse(""), require_staff=require_staff, get_db=get_db,
            get_signer=lambda: SimpleNamespace(dumps=lambda payload: self.cookies.append(payload) or "signed"),
            cookie_secure=lambda _request: False,
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def _change(self, member: Member, *, current: str = PASSWORD, new: str = NEW_PASSWORD) -> str:
        with (
            patch("app.services.pasarguard.get_pg_for_principal", new=AsyncMock(return_value=self.own)),
            patch("app.services.pasarguard.get_pg", new=MagicMock(return_value=self.owner)),
        ):
            async with self._client(member) as client:
                response = await client.post("/security/credentials", data={
                    "old_username": member.pg_username, "current_password": current, "new_password": new,
                })
        return response.headers["location"]

    async def _stored(self, member: Member) -> tuple[str, str]:
        async with self.Session() as session:
            identity = await session.get(OrgPrincipalWebIdentity, member.identity_id)
            principal = await session.get(OrgPrincipal, member.principal_id)
            return identity.web_password_hash, decrypt_secret(principal.pg_password_enc)

    async def test_both_levels_change_web_and_panel_password_and_stay_signed_in(self) -> None:
        for member in (self.parent, self.child):
            with self.subTest(member=member.pg_username):
                self.assertIn("/security?ok=", await self._change(member))
                web_hash, panel_password = await self._stored(member)
                self.assertTrue(verify_password_hash(NEW_PASSWORD, web_hash))
                self.assertEqual(panel_password, NEW_PASSWORD)
                self.own.modify_admin.assert_awaited_with(member.pg_username, {"password": NEW_PASSWORD})
                self.assertEqual(self.cookies[-1]["pv"], password_version(web_hash))
        self.owner.modify_admin.assert_not_awaited()

    async def test_a_role_that_may_not_edit_admins_still_changes_its_own_password(self) -> None:
        self.own.modify_admin.side_effect = PasarGuardError("denied", status_code=403)
        self.assertIn("ok=", await self._change(self.child))
        self.owner.modify_admin.assert_awaited_once_with("sub_one", {"password": NEW_PASSWORD})

    async def test_wrong_current_password_touches_nothing(self) -> None:
        self.assertIn("err=", await self._change(self.child, current="WrongPassA12!@"))
        self.own.modify_admin.assert_not_awaited()
        self.assertEqual((await self._stored(self.child))[1], PASSWORD)

    async def test_a_panel_timeout_keeps_the_old_password(self) -> None:
        self.own.modify_admin.side_effect = PasarGuardError("timeout")
        self.assertIn("err=", await self._change(self.child))
        web_hash, panel_password = await self._stored(self.child)
        self.assertTrue(verify_password_hash(PASSWORD, web_hash))
        self.assertEqual(panel_password, PASSWORD)
        self.owner.modify_admin.assert_not_awaited()

    async def test_closed_panel_access_changes_the_web_password_only(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.child.profile_id)).allow_pg_panel_access = False
            await session.commit()
        self.assertIn("ok=", await self._change(self.child))
        web_hash, panel_password = await self._stored(self.child)
        self.assertTrue(verify_password_hash(NEW_PASSWORD, web_hash))
        self.assertEqual(panel_password, PASSWORD)
        self.own.modify_admin.assert_not_awaited()

    async def test_only_a_refusal_falls_back_to_the_owner_login(self) -> None:
        self.own.modify_admin.side_effect = PasarGuardError("bad", status_code=422)
        with self.assertRaises(PasarGuardError):
            await set_own_admin_password(self.own, "x", NEW_PASSWORD)
