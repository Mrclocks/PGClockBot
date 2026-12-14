"""The security page tells the signed-in role how its web and Telegram identities relate."""

from __future__ import annotations

from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness


class IdentityHelpTests(RoutesHarness):
    async def test_the_security_page_explains_the_owners_web_and_telegram_identities(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}"
        page = (await self.client.get("/security", headers={"cookie": cookie})).text
        self.assertIn("هویت ادمین وب و تلگرام", page)
        self.assertIn("ADMIN_IDS", page)
