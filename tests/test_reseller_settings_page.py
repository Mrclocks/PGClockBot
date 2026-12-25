"""«تنظیمات نمایندگی» is the owner's page: it opens for no one else and a save returns to it."""

from __future__ import annotations

from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

PATH = "/resellers/settings"


class ResellerSettingsPageTests(RoutesHarness):
    async def get(self, session: dict):
        return await self.client.get(PATH, headers={"cookie": f"session={self.signer.dumps(session)}"})

    async def test_the_owner_sees_the_request_switch_and_both_addresses(self) -> None:
        response = await self.get(OWNER_SESSION)
        self.assertEqual(response.status_code, 200)
        for name in ("show_reseller_apply", "reseller_panel_base_url", "reseller_pg_panel_base_url"):
            self.assertIn(f'name="{name}"', response.text)
        self.assertIn('href="/resellers"', response.text)

    async def test_a_representative_cannot_open_it(self) -> None:
        for session in ({"role": "reseller", "bot_user_id": 7, "username": "shop7"}, {"role": "admin", "username": "x"}):
            with self.subTest(session=session):
                self.assertNotEqual((await self.get(session)).status_code, 200)
