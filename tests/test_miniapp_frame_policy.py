"""Only the Mini App may load Telegram's script and be framed by Telegram; panel pages stay unframeable."""

from __future__ import annotations

from tests.test_update_owner_only import RoutesHarness


def csp_directives(header: str) -> dict[str, str]:
    parts = (part.strip().split(" ", 1) for part in header.split(";") if part.strip())
    return {name: rest for name, rest in parts}


class MiniAppFramePolicyTests(RoutesHarness):
    async def test_the_mini_app_loads_telegram_script_and_may_be_framed_by_telegram(self) -> None:
        response = await self.client.get("/miniapp")
        csp = csp_directives(response.headers["content-security-policy"])
        self.assertIn("https://telegram.org", csp["script-src"])
        self.assertIn("https://web.telegram.org", csp["frame-ancestors"])
        self.assertEqual(response.headers["x-frame-options"], "SAMEORIGIN")

    async def test_a_panel_page_allows_neither(self) -> None:
        response = await self.client.get("/login")
        csp = csp_directives(response.headers["content-security-policy"])
        self.assertNotIn("telegram.org", csp["script-src"])
        self.assertEqual(csp["frame-ancestors"], "'none'")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
