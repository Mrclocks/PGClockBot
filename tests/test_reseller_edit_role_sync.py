"""Saving a reseller's edit form pushes the chosen PasarGuard role to the reseller's panel admin."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import ResellerProfile
from app.services.pasarguard import PasarGuardError
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

PANEL_ADMIN = "shopadmin"


class ResellerEditRoleSyncTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                                  .values(pg_admin_username=PANEL_ADMIN, pg_role_id=1))
            await session.commit()
        self.panel = MagicMock(modify_admin=AsyncMock(return_value={}))
        patcher = patch("app.services.pasarguard.get_pg", return_value=self.panel)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def save(self, role: str) -> httpx.Response:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        form = {"csrf_token": "token", "is_active": "1", "pg_admin_username": PANEL_ADMIN, "pg_role_id": role}
        return await self.client.post("/resellers/5/edit", headers=headers, data=form)

    async def saved_role(self) -> int | None:
        async with self.Session() as session:
            return await session.scalar(select(ResellerProfile.pg_role_id).where(ResellerProfile.user_id == 5))

    async def test_a_new_role_is_pushed_to_the_panel_admin(self) -> None:
        response = await self.save("3")
        self.assertNotIn("err=", response.headers["location"])
        self.panel.modify_admin.assert_awaited_once_with(PANEL_ADMIN, {"role_id": 3})
        self.assertEqual(await self.saved_role(), 3)

    async def test_a_panel_refusal_is_reported_and_the_role_is_not_saved(self) -> None:
        self.panel.modify_admin.side_effect = PasarGuardError("forbidden", 403)
        response = await self.save("3")
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.saved_role(), 1)
