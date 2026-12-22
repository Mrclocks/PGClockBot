"""A host made from the web panel is created with the panel account of whoever is signed in."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

HOST_FORM = {"remark": "edge", "address": "a.example.com", "port": "443", "inbound_tag": "vless",
             "priority": "0", "csrf_token": "token"}


def fake_panel() -> SimpleNamespace:
    return SimpleNamespace(get_inbounds=AsyncMock(return_value=[{"tag": "vless"}]), create_host=AsyncMock())


class HostCreateClientTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.platform_panel = fake_panel()
        self.shop_panel = fake_panel()
        self.shop_lookup = AsyncMock(return_value=self.shop_panel)
        for target, value in (
            # Page access is covered elsewhere; these tests are about which panel account is used.
            ("app.services.authz.can_pg_page", lambda *_a, **_k: True),
            ("app.services.principal_pg_authz.staff_may_pg_page", lambda *_a, **_k: True),
            ("app.api.pg_user_pages.staff_pg_action", lambda *_a, **_k: True),
            ("app.api.pg_catalog_pages.staff_pg_action", lambda *_a, **_k: True),
            ("app.api.pg_node_pages.staff_pg_action", lambda *_a, **_k: True),
            ("app.api.pg_user_pages.assert_can_mutate_owned_users", AsyncMock()),
            ("app.api.pg_catalog_pages.assert_can_mutate_owned_users", AsyncMock()),
            ("app.services.pg_object_edit.staff_pg_action", lambda *_a, **_k: True),
            ("app.services.pg_object_edit.assert_can_mutate_owned_users", AsyncMock()),
            ("app.api.pg_pages.get_pg", lambda: self.platform_panel),
            ("app.api.pg_page_common.get_pg", lambda: self.platform_panel),
            ("app.api.pg_admin_pages.get_pg", lambda: self.platform_panel),
            ("app.api.pg_page_common.get_pg", lambda: self.platform_panel),
            ("app.api.pg_admin_pages.get_pg", lambda: self.platform_panel),
            ("app.api.pg_page_common.get_pg_for_reseller", self.shop_lookup),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def create_host(self, session_payload: dict):
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post("/pg/hosts", headers=headers, data=HOST_FORM)

    async def test_a_shop_creates_the_host_with_its_own_panel_account(self) -> None:
        response = await self.create_host(SHOP_SESSION)
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual(self.shop_lookup.await_args.args[1], 5)
        self.shop_panel.create_host.assert_awaited_once()
        self.platform_panel.create_host.assert_not_awaited()

    async def test_the_owner_creates_the_host_with_the_platform_account(self) -> None:
        response = await self.create_host(OWNER_SESSION)
        self.assertIn("ok=", response.headers["location"])
        self.platform_panel.create_host.assert_awaited_once()
        self.shop_panel.create_host.assert_not_awaited()

    async def test_an_inbound_the_account_cannot_see_is_refused(self) -> None:
        self.shop_panel.get_inbounds.return_value = [{"tag": "other"}]
        response = await self.create_host(SHOP_SESSION)
        self.assertIn("err=", response.headers["location"])
        self.shop_panel.create_host.assert_not_awaited()
