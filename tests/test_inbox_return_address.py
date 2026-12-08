"""The inbox's dismiss buttons send the panel user back only to a page of this panel."""
from __future__ import annotations

from urllib.parse import urlsplit

from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

FOREIGN = ("//evil.example/x", "https://evil.example/x", "/\\evil.example", "/inbox\r\nLocation: https://evil.example")


class InboxReturnAddressTests(RoutesHarness):
    async def post(self, path: str, return_to: str):
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        return await self.client.post(
            path,
            headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
            data={"csrf_token": "token", "return_to": return_to, "alert_key": "tickets", "mode": "until_new"},
        )

    async def test_a_foreign_return_address_falls_back_to_the_inbox(self) -> None:
        for path in ("/inbox/dismiss", "/inbox/dismiss/reset"):
            for return_to in FOREIGN:
                with self.subTest(path=path, return_to=return_to):
                    response = await self.post(path, return_to)
                    self.assertEqual(response.status_code, 303)
                    target = urlsplit(response.headers["location"])
                    self.assertEqual((target.scheme, target.netloc, target.path), ("", "", "/inbox"))

    async def test_a_page_of_the_panel_is_kept(self) -> None:
        response = await self.post("/inbox/dismiss/reset", "/finance?tab=orders")
        self.assertTrue(response.headers["location"].startswith("/finance?tab=orders"))
