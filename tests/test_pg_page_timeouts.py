"""A panel that does not answer in time is a message on the page or in the modal, never an error page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from app.api.pg_route_support import PANEL_SILENT
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase

MODALS = (
    "/pg/admins/ali/edit",
    "/pg/users/7/owner",
    "/pg/users/filter",
    "/pg/users/7/devices",
    "/pg/templates/new",
    "/pg/templates/4/edit",
    "/pg/hosts/new",
    "/pg/hosts/5/edit",
    "/pg/users/7/usage",
    "/pg/nodes/3/usage",
    "/pg/admins/ali/usage",
    "/pg/roles/new",
    "/pg/roles/5/edit",
)
ACTIONS = (
    "/pg/admins/ali/edit",
    "/pg/admins/ali/reset-usage",
    "/pg/users/7/owner",
    "/pg/nodes/3/edit",
    "/pg/users/7/devices/2/delete",
    "/pg/users/7/devices/reset",
    "/pg/templates/4/edit",
    "/pg/hosts/5/edit",
    "/pg/users/bulk",
    "/pg/roles",
    "/pg/roles/5/edit",
    "/pg/roles/5/delete",
)
FORM = {
    "reason": "cleanup", "name": "x", "address": "a.example", "remark": "h", "admin_username": "ali",
    "what": "time", "direction": "add", "days": "1",
}


class SilentPanel:
    """Knows who is signed in; every other call times out."""

    async def get_current_admin(self) -> dict[str, Any]:
        return {"id": 1, "username": "root", "role": OWNER_ROLE}

    async def get_node(self, node_id: int) -> dict[str, Any]:
        return {"id": node_id, "name": "n", "address": "node.example"}

    async def get_host(self, host_id: int) -> dict[str, Any]:
        return {"id": host_id, "remark": "h", "address": ["host.example"], "inbound_tag": "vless"}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        async def call(*_args: Any, **_kwargs: Any) -> Any:
            raise httpx.ReadTimeout("10.0.0.1 did not answer")

        return call


class PanelTimeoutTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(SilentPanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_a_modal_says_the_panel_did_not_answer(self) -> None:
        for path in MODALS:
            with self.subTest(path=path):
                page = await self.get_page(path)
                self.assertEqual(page.status_code, 403)
                self.assertIn(PANEL_SILENT, page.text)

    async def test_an_action_returns_to_the_page_with_the_message(self) -> None:
        for path in ACTIONS:
            with self.subTest(path=path):
                self.assertEqual((await self.post(path, FORM))["err"], [PANEL_SILENT])
