"""Renaming a panel login, through the unified credentials form or the older username form, never takes
another login's name, and a shop's login stays its panel admin's name."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlalchemy import insert, select, update

from app.db.models import PgStaffAccess, ResellerProfile
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness


class LegacyUsernameRenameTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.owner_rename = MagicMock(side_effect=lambda name: name)
        for target, value in (
            ("app.api.security.verify_password_hash", lambda *_a: True),
            ("app.api.security.verify_web_admin", lambda *_a: True),
            ("app.api.security.load_web_admin", lambda: {"username": "owner"}),
            ("app.api.security.change_web_admin_username", self.owner_rename),
            ("app.api.security.update_env_keys", MagicMock()),
            ("app.api.security.change_web_admin_password", MagicMock()),
            ("app.services.pg_staff_access.fetch_pg_admin_gate", AsyncMock(return_value=("ok", {}))),
            ("app.services.pg_staff_access._PG_GATE_CACHE", {}),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                               .values(pg_admin_username="shopadmin"))
            await conn.execute(insert(PgStaffAccess).values(
                pg_username="staff1", web_username="staff1", web_password_hash="x", is_active=True))

    async def rename(self, session: dict, new_username: str, *, unified: bool = False) -> httpx.Response:
        headers = {"cookie": f"session={self.signer.dumps(session)}; csrf=token", "origin": "http://panel.test"}
        form = {"csrf_token": "token", "current_password": "pw", "new_username": new_username}
        if unified:
            form.update(old_username="owner", new_password="Strong-PASS-12!")
        path = "/security/credentials" if unified else "/security/username"
        return await self.client.post(path, headers=headers, data=form)

    def refused(self, response: httpx.Response) -> bool:
        location = urlsplit(response.headers["location"])
        self.assertEqual(location.path, "/security")
        return "err" in parse_qs(location.query)

    async def shop_login(self) -> str:
        async with self.engine.connect() as conn:
            return await conn.scalar(select(ResellerProfile.web_username).where(ResellerProfile.user_id == 5))

    async def test_a_shop_may_only_take_its_panel_admin_name(self) -> None:
        self.assertTrue(self.refused(await self.rename(SHOP_SESSION, "another")))
        self.assertEqual(await self.shop_login(), "shop")
        self.assertFalse(self.refused(await self.rename(SHOP_SESSION, "shopadmin")))
        self.assertEqual(await self.shop_login(), "shopadmin")

    async def test_the_owner_cannot_take_a_shop_or_staff_login(self) -> None:
        for unified in (False, True):
            for taken in ("Shop", "STAFF1"):
                with self.subTest(unified=unified, name=taken):
                    self.assertTrue(self.refused(await self.rename(OWNER_SESSION, taken, unified=unified)))
        self.owner_rename.assert_not_called()

    async def test_the_owner_may_take_a_free_name(self) -> None:
        for unified in (False, True):
            with self.subTest(unified=unified):
                self.assertFalse(self.refused(await self.rename(OWNER_SESSION, "newowner", unified=unified)))
        self.assertEqual(self.owner_rename.call_count, 2)
