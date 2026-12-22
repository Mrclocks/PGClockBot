"""Every PasarGuard write route in the web panel: no write without the action permission, and a shop's writes go
through the shop's own panel account, never the platform's.

The routes are read from the running app, so a new write route is covered without editing this file.
"""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, patch

from app.api import app as app_module
from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

PG_WRITE_MODULES = ("app.api.pg_user_pages", "app.api.pg_catalog_pages", "app.api.pg_node_pages")
READ_PREFIXES = ("get", "list", "fetch")
FORM = {"csrf_token": "token", "name": "n1", "data_limit_gb": "1", "expire_days": "1", "remark": "r",
        "address": "a.example.com", "port": "443", "inbound_tag": "vless", "priority": "0", "username": "user1",
        "password": "Pass-12345", "action": "delete", "ids": "1", "reason": "checked by staff", "note": "x",
        "group_ids": "1", "template_id": "1", "data_limit": "1", "expire": "1", "status": "active",
        "core_config_id": "1", "api_key": "k", "server_ca": "cert"}


class UserActions(dict):
    """Every per-user action answered with the same yes or no, whatever its key."""

    def __init__(self, allowed: bool) -> None:
        super().__init__()
        self.allowed = allowed

    def __missing__(self, _key: str) -> bool:
        return self.allowed

    def get(self, _key: str, _default: object = None) -> bool:
        return self.allowed


class RecordingPanel:
    """A panel client that answers every call and remembers which ones changed something."""

    def __init__(self) -> None:
        self.writes: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def call(*_args: Any, **_kwargs: Any) -> Any:
            if not name.startswith(READ_PREFIXES):
                self.writes.append(name)
            if name == "get_inbounds":
                return [{"tag": FORM["inbound_tag"]}]
            return [] if name.endswith("s") else {}
        return call


def pg_write_paths(*, admins: bool) -> list[str]:
    app = app_module.create_api_app()
    paths = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/pg") and "POST" in (getattr(route, "methods", None) or set()):
            if path.startswith("/pg/admins") == admins:
                paths.append(re.sub(r"\{[^}]+\}", "1", path))
    return paths


class PgWriteRouteCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.platform_panel = RecordingPanel()
        self.shop_panel = RecordingPanel()
        for target, value in (
            ("app.api.pg_pages.get_pg", lambda: self.platform_panel),
            ("app.api.pg_page_common.get_pg", lambda: self.platform_panel),
            ("app.api.pg_admin_pages.get_pg", lambda: self.platform_panel),
            ("app.api.pg_page_common.get_pg", lambda: self.platform_panel),
            ("app.api.pg_admin_pages.get_pg", lambda: self.platform_panel),
            ("app.api.pg_page_common.get_pg_for_reseller", AsyncMock(return_value=self.shop_panel)),
            ("app.api.pg_user_pages.assert_can_mutate_owned_users", AsyncMock()),
            ("app.api.pg_catalog_pages.assert_can_mutate_owned_users", AsyncMock()),
            ("app.services.pg_object_edit.assert_can_mutate_owned_users", AsyncMock()),
        ):
            self.start(target, value)

    def start(self, target: str, value: Any) -> None:
        patcher = patch(target, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_pg_pages(self) -> None:
        # Page access has its own tests; these are about the action gate and the panel account.
        self.start("app.services.authz.can_pg_page", lambda *_a, **_k: True)
        self.start("app.services.principal_pg_authz.staff_may_pg_page", lambda *_a, **_k: True)
        self.start("app.services.pg_read.effective_pg_menu_keys", lambda *_a, **_k: ["pg_users", "pg_templates",
                                                                           "pg_groups", "pg_hosts", "pg_nodes"])

    async def post_each(self, paths: list[str]) -> dict[str, int]:
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        statuses = {}
        for path in paths:
            statuses[path] = (await self.client.post(path, headers=headers, data=FORM)).status_code
        return statuses


class PgWriteRouteTests(PgWriteRouteCase):
    async def test_without_the_action_permission_no_route_writes_to_any_panel(self) -> None:
        self.open_pg_pages()
        for module in (*PG_WRITE_MODULES, "app.services.pg_object_edit"):
            self.start(f"{module}.staff_pg_action", lambda *_a, **_k: False)
        self.start("app.api.pg_user_pages.staff_user_actions", lambda *_a, **_k: UserActions(False))
        paths = pg_write_paths(admins=False)
        self.assertGreaterEqual(len(paths), 25)
        statuses = await self.post_each(paths)
        self.assertEqual([p for p, s in statuses.items() if s >= 500], [])
        self.assertEqual((self.shop_panel.writes, self.platform_panel.writes), ([], []))

    async def test_a_shop_writes_with_its_own_account_and_never_the_platforms(self) -> None:
        self.open_pg_pages()
        for module in (*PG_WRITE_MODULES, "app.services.pg_object_edit"):
            self.start(f"{module}.staff_pg_action", lambda *_a, **_k: True)
        self.start("app.api.pg_user_pages.staff_user_actions",
                   lambda *_a, **_k: UserActions(True))
        await self.post_each(pg_write_paths(admins=False))
        self.assertEqual(self.platform_panel.writes, [])
        self.assertGreaterEqual(len(set(self.shop_panel.writes)), 6, self.shop_panel.writes)

    async def test_a_shop_cannot_use_any_admin_account_route(self) -> None:
        paths = pg_write_paths(admins=True)
        self.assertGreaterEqual(len(paths), 5)
        await self.post_each(paths)
        self.assertEqual((self.shop_panel.writes, self.platform_panel.writes), ([], []))
