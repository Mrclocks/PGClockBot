"""Owner-only menu entries appear in the rendered panel for the Owner and for nobody else."""
from __future__ import annotations

from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

OWNER_ONLY_LINK = 'href="/settings?tab=system"'


class OwnerMenuTests(RoutesHarness):
    async def menu(self, session: dict) -> str:
        response = await self.client.get("/panel-settings", headers={"cookie": f"session={self.signer.dumps(session)}"})
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_owner_sees_the_system_settings(self) -> None:
        self.assertIn(OWNER_ONLY_LINK, await self.menu(OWNER_SESSION))

    async def test_a_shop_does_not(self) -> None:
        self.assertNotIn(OWNER_ONLY_LINK, await self.menu(SHOP_SESSION))
