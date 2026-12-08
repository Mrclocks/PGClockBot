"""Taking the shop role away from a shop owner on the web panel removes the shop, not just the label."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.db.models import BotUser, ResellerProfile
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SHOP_OWNER_ID = 5


class ShopRoleRemovalTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.revoked_notice = AsyncMock()
        for target, value in (
            ("app.services.resellers.notify_reseller_revoked", self.revoked_notice),
            ("app.services.notifications.notify_account_edit", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_demoting_a_shop_owner_removes_the_shop(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        response = await self.client.post(
            f"/users/{SHOP_OWNER_ID}/role",
            headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
            data={"csrf_token": "token", "role": "user", "reason": "shop closed by owner"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("ok=", response.headers["location"])
        async with self.engine.connect() as conn:
            role = await conn.scalar(select(BotUser.role).where(BotUser.id == SHOP_OWNER_ID))
            profiles = await conn.scalar(select(func.count()).select_from(ResellerProfile)
                                         .where(ResellerProfile.user_id == SHOP_OWNER_ID))
        self.assertEqual((role, profiles), ("user", 0))
        self.revoked_notice.assert_awaited_once()
