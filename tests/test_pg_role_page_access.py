"""A shop's PasarGuard role decides which panel pages it opens and which user actions it sees and can run.

The role is read live from the shop's own panel account, as on a real request.
"""
from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy import update

from app.api.pg_no_access import PgPagesUnavailable
from app.db.models import ResellerProfile
from app.services.pasarguard import PasarGuardError
from app.services.pg_quota import PgQuotaError
from app.services.provision_gate import ProvisionError
from tests.test_pg_write_routes_authz import FORM, RecordingPanel, pg_write_paths
from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

SHOP_ADMIN = "shopadmin"
ALLOWED_GROUP = 2
OTHER_GROUP = 5
SHOP_USER = {"id": 1, "username": "user1", "status": "active", "admin": {"username": SHOP_ADMIN}}


class RolePanel(RecordingPanel):
    """The shop's panel account, answering its current admin with a fixed role."""

    def __init__(self, permissions: dict[str, Any], access: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.role = {"id": 7, "is_owner": False, "permissions": permissions, "access": access or {}}
        self.groups_opened: list[int] = []

    async def get_current_admin(self) -> dict[str, Any]:
        return {"username": SHOP_ADMIN, "role": self.role}

    async def get_group(self, group_id: int) -> dict[str, Any]:
        self.groups_opened.append(int(group_id))
        return {"id": group_id, "name": f"g{group_id}", "inbound_tags": []}

    async def get_users(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"users": [SHOP_USER], "total": 1}

    async def get_user_by_id(self, _user_id: int, **_kwargs: Any) -> dict[str, Any]:
        return dict(SHOP_USER)

    async def get_user_template(self, template_id: int) -> dict[str, Any]:
        return {"id": template_id, "name": "t1", "group_ids": [ALLOWED_GROUP]}


class PgRoleCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                               .values(pg_admin_username=SHOP_ADMIN))
        self.panel: RolePanel | None = None

    def use_role(self, permissions: dict[str, Any], access: dict[str, Any] | None = None) -> RolePanel:
        self.panel = RolePanel(permissions, access)
        for target in ("app.services.pasarguard.get_pg_for_reseller", "app.api.pg_page_common.get_pg_for_reseller",
                       "app.services.pg_read.get_pg_for_reseller"):
            patcher = patch(target, AsyncMock(return_value=self.panel))
            patcher.start()
            self.addCleanup(patcher.stop)
        gate = AsyncMock(return_value=("ok", {"username": SHOP_ADMIN}))
        for target, value in (
            ("app.services.pg_staff_access.fetch_pg_admin_gate", gate),
            ("app.services.pg_staff_access._PG_GATE_CACHE", {}),
            ("app.api.pg_user_pages.assert_can_mutate_owned_users", AsyncMock()),
            ("app.api.pg_catalog_pages.assert_can_mutate_owned_users", AsyncMock()),
            ("app.services.pg_object_edit.assert_can_mutate_owned_users", AsyncMock()),
            ("app.api.pg_user_pages.notify_customers", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return self.panel

    async def get(self, path: str):
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        return await self.client.get(path, headers={"cookie": cookie})

    async def post(self, path: str, data: dict[str, str]):
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, headers=headers, data={"csrf_token": "token", **data})


class PageAccessTests(PgRoleCase):
    async def test_a_page_the_role_does_not_open_sends_the_shop_to_a_page_it_does(self) -> None:
        self.use_role({"templates": {"read": True}})
        response = await self.get("/pg/users")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/pg")

    async def assert_told_and_still_signed_in(self, path: str, status: int, title: str) -> str:
        response = await self.get(path)
        self.assertEqual(response.status_code, status)
        self.assertIn(title, response.text)
        self.assertNotIn("session=", response.headers.get("set-cookie", ""))
        self.assertIn('href="/home"', response.text)
        self.assertNotIn('href="/logout"', response.text)
        self.assertEqual((await self.get("/home")).status_code, 200)
        return response.text

    async def test_a_role_with_no_panel_page_is_told_so_and_stays_signed_in(self) -> None:
        self.use_role({})
        for path in ("/pg", "/pg/users"):
            with self.subTest(path=path):
                await self.assert_told_and_still_signed_in(path, 403, "به این بخش دسترسی ندارید")

    async def test_an_unreachable_panel_offers_a_retry_and_keeps_the_session(self) -> None:
        self.use_role({"users": {"read": True}})
        with patch("app.services.pasarguard.get_pg_for_reseller", AsyncMock(side_effect=PasarGuardError("10.0.0.7 down"))):
            page = await self.assert_told_and_still_signed_in("/pg", 503, "اتصال به پاسارگارد برقرار نشد")
        self.assertIn("تلاش دوباره", page)
        self.assertNotIn("10.0.0.7", page)
        self.assertEqual((await self.get("/pg")).status_code, 200)

    async def test_a_role_that_cannot_be_read_counts_as_an_outage(self) -> None:
        panel = self.use_role({"users": {"read": True}})
        with patch.object(panel, "get_current_admin", AsyncMock(side_effect=PasarGuardError("timeout"))), \
             patch("app.services.pg_staff_access.resolve_pg_role_id_for_admin", AsyncMock(return_value=None)):
            await self.assert_told_and_still_signed_in("/pg", 503, "اتصال به پاسارگارد برقرار نشد")

    async def test_a_shop_without_a_panel_account_is_told_it_is_not_linked(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(pg_admin_username=None))
        await self.assert_told_and_still_signed_in("/pg", 403, "پاسارگارد وصل نیست")

    def test_only_a_person_with_their_own_home_is_sent_there(self) -> None:
        self.assertTrue(PgPagesUnavailable({"role": "reseller", "bot_user_id": 5}).has_home)
        self.assertFalse(PgPagesUnavailable({"role": "principal", "org_depth": 1}).has_home)


class UserActionTests(PgRoleCase):
    EDIT_ONLY = {"users": {"read": True, "create": True, "update": True}}

    async def test_a_name_opens_the_edit_form_only_for_a_role_that_edits_users(self) -> None:
        name = re.compile(r'<button [^>]*data-modal-open="modal-pg-user-edit"[^>]*data-uid="1"[^>]*>' + SHOP_USER["username"])
        self.use_role(self.EDIT_ONLY)
        self.assertRegex((await self.get("/pg/users")).text, name)
        self.use_role({"users": {"read": True}})
        page = (await self.get("/pg/users")).text
        self.assertIn(SHOP_USER["username"], page)
        self.assertNotRegex(page, r'<button [^>]*data-modal-open="modal-pg-user-edit"')

    async def test_editing_users_does_not_offer_reset_or_revoke(self) -> None:
        self.use_role(self.EDIT_ONLY)
        response = await self.get("/pg/users")
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/pg/users/1/disable"', response.text)
        self.assertNotIn('action="/pg/users/1/reset"', response.text)
        self.assertNotIn('action="/pg/users/1/revoke"', response.text)

    async def test_editing_users_does_not_allow_reset_or_revoke(self) -> None:
        panel = self.use_role(self.EDIT_ONLY)
        for action in ("reset", "revoke"):
            response = await self.post(f"/pg/users/1/{action}", {"reason": "checked by staff"})
            self.assertEqual(response.status_code, 303, action)
            self.assertIn("err=", response.headers["location"], action)
        self.assertEqual(panel.writes, [])

    async def test_a_role_with_reset_and_revoke_runs_them(self) -> None:
        panel = self.use_role({"users": {"read": True, "create": True, "reset_usage": True, "revoke_sub": True}})
        page = await self.get("/pg/users")
        self.assertIn('action="/pg/users/1/reset"', page.text)
        self.assertIn('action="/pg/users/1/revoke"', page.text)
        for action in ("reset", "revoke"):
            await self.post(f"/pg/users/1/{action}", {"reason": "checked by staff"})
        self.assertIn("revoke_sub_by_id", panel.writes)
        self.assertTrue(any("reset" in name for name in panel.writes), panel.writes)


class GroupAllowListTests(PgRoleCase):
    ROLE = {"groups": {"read": True, "update": True}}

    async def test_a_group_outside_the_allow_list_is_not_opened_for_editing(self) -> None:
        panel = self.use_role(self.ROLE, {"allowed_group_ids": [ALLOWED_GROUP]})
        response = await self.get(f"/pg/groups?edit={OTHER_GROUP}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(OTHER_GROUP, panel.groups_opened)
        self.assertIn("گروه خارج از دسترسی شماست", response.text)

    async def test_a_group_on_the_allow_list_opens_for_editing(self) -> None:
        panel = self.use_role(self.ROLE, {"allowed_group_ids": [ALLOWED_GROUP]})
        response = await self.get(f"/pg/groups?edit={ALLOWED_GROUP}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(ALLOWED_GROUP, panel.groups_opened)


class CreateUserTests(PgRoleCase):
    async def test_a_shop_creates_users_with_its_own_account_only(self) -> None:
        panel = self.use_role({"users": {"read": True, "create": True}, "templates": {"read": True}},
                              {"allowed_template_ids": [1]})
        platform = RecordingPanel()
        for target, value in (
            ("app.api.pg_pages.get_pg", lambda: platform),
            ("app.api.pg_page_common.get_pg", lambda: platform),
            ("app.api.pg_admin_pages.get_pg", lambda: platform),
            ("app.api.pg_page_common.get_pg", lambda: platform),
            ("app.api.pg_admin_pages.get_pg", lambda: platform),
            ("app.services.pg_user_write.assert_provision_create", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for mode in ("template", "custom"):
            response = await self.post("/pg/users", {"username": f"new_{mode}", "mode": mode, "template_id": "1",
                                                     "data_limit_gb": "1", "expire_days": "1", "group_ids": "1"})
            self.assertEqual(response.status_code, 303, mode)
        self.assertIn("create_user_from_template", panel.writes)
        self.assertEqual(platform.writes, [])


class ObjectAllowListTests(PgRoleCase):
    """Editing or deleting a template or group the role's allow-list does not include changes nothing."""

    ROLE = {"templates": {"read": True, "update": True, "delete": True},
            "groups": {"read": True, "update": True, "delete": True}}
    ACCESS = {"allowed_template_ids": [1], "allowed_group_ids": [ALLOWED_GROUP]}
    FORM = {"name": "renamed", "expire_days": "30", "data_limit_gb": "1", f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP),
            "inbound_tags": "vless", "reason": "checked by staff"}

    async def post_all(self, template_id: int, group_id: int) -> None:
        for path in (f"/pg/templates/{template_id}/edit", f"/pg/templates/{template_id}/delete",
                     f"/pg/groups/{group_id}/edit", f"/pg/groups/{group_id}/delete"):
            response = await self.post(path, self.FORM)
            self.assertEqual(response.status_code, 303, path)

    async def test_objects_outside_the_allow_list_are_not_changed(self) -> None:
        panel = self.use_role(self.ROLE, self.ACCESS)
        await self.post_all(9, OTHER_GROUP)
        self.assertEqual(panel.writes, [])

    async def test_objects_on_the_allow_list_are_changed(self) -> None:
        panel = self.use_role(self.ROLE, self.ACCESS)
        panel.__class__ = ListingPanel
        await self.post_all(1, ALLOWED_GROUP)
        self.assertEqual(set(panel.writes), {"modify_user_template", "delete_user_template", "modify_group",
                                             "delete_group"})


HOST = {"id": 1, "remark": "h1", "address": "a.example.com", "port": 443, "inbound_tag": "vless"}


class ListingPanel(RolePanel):
    """A panel account with one template, one group and one host to list."""

    async def get_user_templates(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": 1, "name": "t1", "group_ids": [ALLOWED_GROUP]}]

    async def get_groups_simple(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": ALLOWED_GROUP, "name": "g2"}, {"id": OTHER_GROUP, "name": "g5"}]

    async def get_groups(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": ALLOWED_GROUP, "name": "g2", "inbound_tags": ["vless"]}]

    async def get_hosts(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(HOST)]

    async def get_host(self, _host_id: int, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return dict(HOST)


EDIT_FORM_FIELDS = {
    "hosts": {"remark", "address", "port", "inbound_tag"},
    "templates": {"name", "data_limit_gb", "expire_days"},
    "groups": {"name"},
}
# Forms loaded when opened, with the address each posts to; the others are part of their page.
EDIT_FORMS = {kind: (f"/pg/{kind}/1/edit", f"/pg/{kind}/1/edit") for kind in ("templates", "hosts")}


def form_field_names(page: str, action: str) -> set[str]:
    """Names of the fields inside the form that posts to ``action``."""
    form = page.split(f'action="{action}"', 1)[1].split("</form>", 1)[0]
    return set(re.findall(r'\bname="([^"]+)"', form))


class ObjectPageActionTests(PgRoleCase):
    """Template, group and host pages offer exactly the actions the role allows."""

    PAGES = {"templates": ("template", 1), "groups": ("group", ALLOWED_GROUP), "hosts": ("host", 1)}
    ACCESS = {"allowed_template_ids": [1], "allowed_group_ids": [ALLOWED_GROUP]}

    def use_listing_role(self, actions: dict[str, bool]) -> None:
        permissions = {kind: {"read": True, **actions} for kind in self.PAGES}
        self.use_role(permissions, self.ACCESS)
        self.panel.__class__ = ListingPanel

    async def offered(self, kind: str) -> dict[str, bool]:
        noun, object_id = self.PAGES[kind]
        page = (await self.get(f"/pg/{kind}")).text
        return {
            "create": f'data-modal-open="modal-pg-{noun}-create"' in page,
            "edit": f'action="/pg/{kind}/0/edit"' in page or f'data-modal-load="/pg/{kind}/{object_id}/edit"' in page,
            "delete": f'action="/pg/{kind}/{object_id}/delete"' in page,
        }

    async def test_a_read_only_role_is_offered_no_changes(self) -> None:
        self.use_listing_role({})
        for kind in self.PAGES:
            with self.subTest(kind=kind):
                self.assertEqual(await self.offered(kind), {"create": False, "edit": False, "delete": False})

    async def test_a_role_that_may_change_them_is_offered_each_change(self) -> None:
        self.use_listing_role({"create": True, "update": True, "delete": True})
        for kind in self.PAGES:
            with self.subTest(kind=kind):
                self.assertEqual(await self.offered(kind), {"create": True, "edit": True, "delete": True})

    async def test_each_edit_form_posts_the_fields_its_route_reads(self) -> None:
        self.use_listing_role({"update": True})
        for kind, fields in EDIT_FORM_FIELDS.items():
            with self.subTest(kind=kind):
                address, action = EDIT_FORMS.get(kind, (f"/pg/{kind}", f"/pg/{kind}/0/edit"))
                self.assertLessEqual(fields, form_field_names((await self.get(address)).text, action))


class ObjectEditPermissionTests(PgRoleCase):
    """Editing a host or template, or switching a host on or off, needs the role's update action."""

    FORM = {"name": "renamed", "expire_days": "30", "data_limit_gb": "1", f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP),
            "remark": "h1", "address": "a.example.com", "port": "443", "inbound_tag": "vless", "priority": "0",
            "reason": "checked by staff"}
    PATHS = ("/pg/hosts/1/edit", "/pg/hosts/1/toggle", "/pg/templates/1/edit")

    async def post_edits(self, actions: dict[str, bool]) -> list[str]:
        permissions = {kind: {"read": True, **actions} for kind in ("hosts", "templates", "groups")}
        self.use_role(permissions, {"allowed_template_ids": [1], "allowed_group_ids": [ALLOWED_GROUP]})
        self.panel.__class__ = ListingPanel
        for path in self.PATHS:
            self.assertEqual((await self.post(path, self.FORM)).status_code, 303, path)
        return self.panel.writes

    async def test_without_update_nothing_is_changed(self) -> None:
        self.assertEqual(await self.post_edits({"create": True, "delete": True}), [])

    async def test_with_update_each_edit_reaches_the_panel(self) -> None:
        writes = await self.post_edits({"update": True})
        self.assertEqual(set(writes), {"modify_host", "set_host_disabled", "modify_user_template"})


class NodePanel(ListingPanel):
    """A panel account that also lists one node."""

    async def get_node(self, node_id: int, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"id": node_id, "name": "n1", "status": "connected"}

    async def get_nodes(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": 1, "name": "n1", "status": "connected"}]


class CreateAndNodePermissionTests(PgRoleCase):
    """Creating a template, group or node, and switching or deleting a node, each need their own role action."""

    FORM = {"name": "n1", "expire_days": "30", "data_limit_gb": "1", f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP),
            "tag_vless": "vless", "address": "node.example.com", "port": "62050", "core_config_id": "1", "api_key": "k",
            "server_ca": "cert", "reason": "checked by staff"}
    POSTS = {
        "/pg/templates": ("templates", "create", "create_user_template"),
        "/pg/groups": ("groups", "create", "create_group"),
        "/pg/nodes": ("nodes", "create", "create_node"),
        "/pg/nodes/1/toggle": ("nodes", "update", "modify_node"),
        "/pg/nodes/1/delete": ("nodes", "delete", "delete_node"),
    }

    def use_actions(self, granted: set[tuple[str, str]]) -> None:
        permissions = {kind: {"read": True} for kind in ("templates", "groups", "nodes")}
        for kind, action in granted:
            permissions[kind][action] = True
        self.use_role(permissions, {"allowed_template_ids": [1], "allowed_group_ids": [ALLOWED_GROUP]})
        self.panel.__class__ = NodePanel

    async def test_without_the_action_nothing_is_written(self) -> None:
        all_other = {(kind, action) for kind in ("templates", "groups", "nodes")
                     for action in ("create", "update", "delete")}
        for path, (kind, action, _write) in self.POSTS.items():
            with self.subTest(path=path):
                self.use_actions(all_other - {(kind, action)})
                self.assertEqual((await self.post(path, self.FORM)).status_code, 303)
                self.assertEqual(self.panel.writes, [])

    async def test_with_the_action_the_write_reaches_the_panel(self) -> None:
        for path, (kind, action, write) in self.POSTS.items():
            with self.subTest(path=path):
                self.use_actions({(kind, action)})
                self.assertEqual((await self.post(path, self.FORM)).status_code, 303)
                self.assertEqual(self.panel.writes, [write])


class QuotaRefusalTests(PgRoleCase):
    """When the shop's panel quota refuses, no write route reaches the panel, whatever the role allows."""

    ACTIONS = {"read": True, "create": True, "update": True, "delete": True, "reconnect": True,
               "reset_usage": True, "revoke_sub": True, "disable": True, "enable": True}
    USER_FORMS = [{"username": f"new_{mode}", "mode": mode, "template_id": "1", "data_limit_gb": "1",
                   "expire_days": "1", "group_ids": "1", "g_1": "1"} for mode in ("template", "custom")]

    def refuse_quota(self) -> None:
        self.use_role({kind: dict(self.ACTIONS) for kind in ("users", "templates", "groups", "hosts")},
                      {"allowed_template_ids": [1], "allowed_group_ids": [1, ALLOWED_GROUP]})
        self.panel.__class__ = ListingPanel
        quota, provision = PgQuotaError("quota closed"), ProvisionError("quota closed")
        for target, error in (("app.api.pg_user_pages.assert_can_mutate_owned_users", quota),
                              ("app.api.pg_catalog_pages.assert_can_mutate_owned_users", quota),
                              ("app.services.pg_quota.assert_can_mutate_owned_users", quota),
                              ("app.services.pg_object_edit.assert_can_mutate_owned_users", quota),
                              ("app.services.pg_user_write.assert_provision_create", provision),
                              ("app.services.pg_user_write.assert_provision_modify", provision)):
            patcher = patch(target, AsyncMock(side_effect=error))
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_a_refused_quota_stops_every_write(self) -> None:
        self.refuse_quota()
        posts = [(path, {**FORM, f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP), "tag_vless": "vless"})
                 for path in pg_write_paths(admins=False) if not path.startswith("/pg/nodes")]
        posts += [("/pg/users", form) for form in self.USER_FORMS]
        written = []
        for path, form in posts:
            self.panel.writes.clear()
            await self.post(path, form)
            written += [(path, write) for write in self.panel.writes]
        self.assertEqual(written, [])


class CallLog:
    """A panel client that records every call made on it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def call(*_args: Any, **_kwargs: Any) -> Any:
            self.calls.append(name)
            return [] if name.endswith("s") else {}
        return call


class ShopReadClientTests(PgRoleCase):
    """A shop's node and inbound pages read from its own panel account, never the platform's."""

    async def test_pages_are_read_with_the_shop_account(self) -> None:
        self.use_role({kind: {"read": True} for kind in ("nodes", "system")})
        self.panel.__class__ = NodePanel
        platform = CallLog()
        for module in ("pg_pages", "pg_page_common", "pg_admin_pages"):
            self.enterContext(patch(f"app.api.{module}.get_pg", lambda: platform))
        for path in ("/pg/nodes", "/pg/inbounds"):
            with self.subTest(path=path):
                self.assertEqual((await self.get(path)).status_code, 200)
        self.assertIn("n1", (await self.get("/pg/nodes")).text)
        self.assertEqual(platform.calls, [])

