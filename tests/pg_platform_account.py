"""The web owner signed in, with the panel's own PasarGuard account answering as a chosen role.

Pages and actions follow that role through the app's own mapping, as on a real request.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from app.services.pg_access import acl_from_admin_payload, with_platform_admins_page
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

OWNER_ROLE: dict[str, Any] = {"id": 1, "name": "owner", "is_owner": True, "permissions": {}}


def capabilities_of(account: dict[str, Any]) -> dict[str, Any]:
    """What the platform probe answers for ``account``."""
    features, role, is_owner = acl_from_admin_payload(account)
    if not is_owner:
        features = with_platform_admins_page(features, role)
    return {"ok": True, "error": None, "username": account["username"], "pg_is_owner": is_owner,
            "pg_role_id": account["role"].get("id"), "features": features, "role": role, "admin": account}


class PlatformAccountCase(RoutesHarness):
    def start(self, target: str, value: Any) -> None:
        patcher = patch(target, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use_platform_account(self, panel: Any, account: dict[str, Any]) -> None:
        self.panel = panel
        for target in (
            "app.api.pg_pages.get_pg", "app.api.pg_page_common.get_pg", "app.api.pg_admin_pages.get_pg",
            "app.services.pasarguard.get_pg", "app.services.pg_read.get_pg",
        ):
            self.start(target, lambda: self.panel)
        self.start("app.services.pg_access.resolve_platform_pg_capabilities",
                   AsyncMock(return_value=capabilities_of(account)))

    def headers(self, session: dict[str, Any] | None = None) -> dict[str, str]:
        cookie = f"session={self.signer.dumps(session or OWNER_SESSION)}; csrf=token"
        return {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}

    async def get_page(self, path: str) -> Any:
        return await self.client.get(path, headers=self.headers())

    async def post(self, path: str, data: dict[str, Any]) -> dict[str, list[str]]:
        """Post a form and return the query of the page it leads back to."""
        response = await self.client.post(path, headers=self.headers(), data={"csrf_token": "token", **data})
        self.assertEqual(response.status_code, 303, response.text[:300])
        return parse_qs(urlsplit(response.headers["location"]).query)
