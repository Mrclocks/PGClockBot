"""Editing a PasarGuard node and choosing its core: the role decides, the key never leaves the panel, and only what
was edited is written, because writing a core or keep-alive restarts the node."""

from __future__ import annotations

from typing import Any

import httpx

from app.services.pasarguard import PasarGuardError
from app.services.pg_node_form import node_edit_payload
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import ListingPanel, PgRoleCase
from tests.test_pg_write_routes_authz import RecordingPanel

GB = 1024**3
SECRET_KEY = "0e6f3a52-1111-4222-8333-444455556666"
NODE = {"id": 1, "name": "DE", "address": "192.0.2.1", "port": 62050, "api_port": 62051, "connection_type": "grpc",
        "core_config_id": 2, "keep_alive": 60, "usage_coefficient": 1.0, "data_limit": 1610612735,
        "data_limit_reset_strategy": "month", "api_key": SECRET_KEY, "server_ca": "-----BEGIN CERTIFICATE-----x",
        "status": "connected"}
FORM = {"name": "DE", "address": "192.0.2.1", "port": "62050", "api_port": "62051", "connection_type": "grpc",
        "core_config_id": "2", "keep_alive": "60", "usage_coefficient": "1", "data_limit_gb": "1.5",
        "data_limit_reset_strategy": "month", "api_key": "", "server_ca": ""}
CORES = [{"id": 2, "name": "main core", "type": "xray"}, {"id": 5, "name": "<b>second</b>", "type": "xray"}]


class NodeCalls:
    """The node and core calls both fake panels share."""

    cores_error: PasarGuardError | None = None

    # Read through __dict__: the fake panels answer any other attribute with a recording call.
    def edits(self) -> list[tuple[int, dict[str, Any]]]:
        return self.__dict__.get("edited", [])

    def count_core_reads(self) -> int:
        return self.__dict__.get("core_reads", 0)

    async def get_node(self, node_id: int, **_kwargs: Any) -> dict[str, Any]:
        return {**NODE, "id": node_id}

    async def get_nodes(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(NODE)]

    async def get_nodes_realtime(self) -> dict[str, Any]:
        return {}

    async def get_cores_simple(self) -> list[dict[str, Any]]:
        self.__dict__["core_reads"] = self.count_core_reads() + 1
        if self.cores_error:
            raise self.cores_error
        return CORES

    async def modify_node(self, node_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self.__dict__["edited"] = [*self.edits(), (node_id, payload)]
        return {}


class OwnerNodePanel(NodeCalls, RecordingPanel):
    pass


class RoleNodePanel(NodeCalls, ListingPanel):
    pass


class NodeEditTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(OwnerNodePanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def edit(self, **fields: str) -> dict[str, list[str]]:
        return await self.post("/pg/nodes/1/edit", {**FORM, **fields})

    def written(self) -> list[tuple[int, dict[str, Any]]]:
        return self.panel.edits()

    async def test_the_untouched_form_writes_nothing(self) -> None:
        self.assertIn("ok", await self.edit())
        self.assertEqual(self.written(), [])

    async def test_only_edited_fields_are_written(self) -> None:
        await self.edit(core_config_id="5", data_limit_gb="0", usage_coefficient="0.5")
        self.assertEqual(self.written(), [(1, {"core_config_id": 5, "data_limit": 0, "usage_coefficient": 0.5})])

    async def test_the_key_is_written_only_when_typed_and_never_shown(self) -> None:
        page = await self.get_page("/pg/nodes/1/edit")
        self.assertEqual(page.status_code, 200)
        for text in (page.text, (await self.get_page("/pg/nodes")).text):
            self.assertNotIn(SECRET_KEY, text)
            self.assertNotIn("CERTIFICATE-----x", text)
        await self.edit(api_key="new-key")
        self.assertEqual(self.written(), [(1, {"api_key": "new-key"})])

    async def test_out_of_range_values_are_refused(self) -> None:
        for field, value in (("port", "70000"), ("api_port", "0"), ("connection_type", "ftp"), ("keep_alive", "-1"),
                             ("usage_coefficient", "nan"), ("usage_coefficient", "-1"), ("data_limit_gb", "1e400"),
                             ("data_limit_gb", "-2"), ("data_limit_reset_strategy", "hourly"), ("name", " "),
                             ("core_config_id", "x")):
            with self.subTest(field=field, value=value):
                self.assertIn("err", await self.edit(**{field: value}))
        self.assertEqual(self.written(), [])

    async def test_cores_are_chosen_by_name_and_names_are_escaped(self) -> None:
        for path in ("/pg/nodes/1/edit", "/pg/nodes/new"):
            page = (await self.get_page(path)).text
            self.assertIn('<option value="2"', page)
            self.assertIn("main core", page)
            self.assertNotIn("<b>second", page)

    async def test_without_a_core_list_the_number_is_asked_for(self) -> None:
        self.panel.cores_error = PasarGuardError("down", status_code=502)
        for path in ("/pg/nodes/1/edit", "/pg/nodes/new"):
            page = await self.get_page(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn('<input name="core_config_id"', page.text)

    async def test_the_list_page_itself_reads_no_core(self) -> None:
        await self.get_page("/pg/nodes")
        self.assertEqual(self.panel.count_core_reads(), 0)

    def test_a_node_without_stored_values_can_be_edited(self) -> None:
        bare = {"id": 1, "name": "DE", "address": "192.0.2.1", "core_config_id": None}
        self.assertEqual(node_edit_payload(bare, {"name": "NL", "address": "192.0.2.1", "core_config_id": ""}),
                         {"name": "NL"})


FINGERPRINT = "ab" * 32


class VersionedPanel(OwnerNodePanel):
    version: Any = "6.0.0"

    async def get_system_stats(self, **_kwargs: Any) -> dict[str, Any]:
        if isinstance(self.version, Exception):
            raise self.version
        return {"version": self.version}

    async def create_node(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.__dict__.setdefault("created", []).append(payload)
        return {}

    def created_bodies(self) -> list[dict[str, Any]]:
        return self.__dict__.get("created", [])


class NodeCertificateTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(VersionedPanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def create(self, **typed: str) -> str:
        return await self.post("/pg/nodes", {**FORM, "api_key": SECRET_KEY, **typed})

    async def test_pasarguard_6_takes_a_node_without_certificate(self) -> None:
        self.assertIn("ok", await self.create())
        (sent,) = self.panel.created_bodies()
        self.assertNotIn("server_ca", sent)
        self.assertNotIn("certificate_sha256", sent)

    async def test_an_older_or_unknown_version_still_needs_the_certificate(self) -> None:
        for version in ("5.6.0", None, 6, "dev", PasarGuardError("no", status_code=403), httpx.ReadTimeout("slow")):
            with self.subTest(version=version):
                self.panel.version = version
                self.assertIn("err", await self.create())
                self.assertNotIn("certificate_sha256", (await self.get_page("/pg/nodes/new")).text)
        self.assertEqual(self.panel.created_bodies(), [])

    async def test_a_fingerprint_the_panel_would_ignore_is_refused_instead_of_dropped(self) -> None:
        for version in ("5.6.0", httpx.ReadTimeout("slow")):
            self.panel.version = version
            self.assertIn("err", await self.create(certificate_sha256=FINGERPRINT))
            self.assertIn("err", await self.create(server_ca="pem", certificate_sha256=FINGERPRINT))
        self.assertEqual(self.panel.created_bodies(), [])
        self.assertIn("ok", await self.create(server_ca="pem"))

    async def test_the_fingerprint_is_checked_and_normalized(self) -> None:
        for bad in ("ab", "zz" * 32, f"{FINGERPRINT}:"):
            self.assertIn("err", await self.create(certificate_sha256=bad))
        self.assertEqual(self.panel.created_bodies(), [])
        self.assertIn("ok", await self.create(certificate_sha256=":".join(["AB"] * 32)))
        self.assertEqual(self.panel.created_bodies()[0]["certificate_sha256"], FINGERPRINT)

    def test_an_edit_writes_and_clears_only_a_changed_fingerprint(self) -> None:
        stored = {**NODE, "certificate_sha256": FINGERPRINT}
        self.assertEqual(node_edit_payload(stored, {**FORM, "certificate_sha256": FINGERPRINT}), {})
        self.assertEqual(node_edit_payload(stored, {**FORM, "certificate_sha256": ""}), {"certificate_sha256": None})
        self.assertEqual(node_edit_payload({**NODE, "certificate_sha256": None}, {**FORM, "certificate_sha256": ""}), {})


class NodeRoleTests(PgRoleCase):
    def use_nodes(self, **permissions: Any) -> None:
        self.use_role({"nodes": {"read": True, **permissions.pop("nodes", {})}, **permissions})
        self.panel.__class__ = RoleNodePanel

    async def test_a_role_without_update_neither_sees_nor_saves_the_form(self) -> None:
        self.use_nodes(nodes={"create": True, "delete": True, "reconnect": True})
        self.assertNotIn("/pg/nodes/1/edit", (await self.get("/pg/nodes")).text)
        self.assertEqual((await self.get("/pg/nodes/1/edit")).status_code, 403)
        await self.post("/pg/nodes/1/edit", {**FORM, "name": "NL"})
        self.assertEqual(self.panel.edits(), [])

    async def test_a_role_without_create_does_not_get_the_create_form(self) -> None:
        self.use_nodes(nodes={"update": True})
        self.assertEqual((await self.get("/pg/nodes/new")).status_code, 403)
        self.assertNotIn("/pg/nodes/new", (await self.get("/pg/nodes")).text)

    async def test_the_core_list_follows_the_role(self) -> None:
        self.use_nodes(nodes={"update": True})
        page = await self.get("/pg/nodes/1/edit")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("main core", page.text)
        self.assertEqual(self.panel.count_core_reads(), 0)
        self.use_nodes(nodes={"update": True}, cores={"read_simple": True})
        self.assertIn("main core", (await self.get("/pg/nodes/1/edit")).text)

    async def test_a_node_the_account_does_not_list_is_out_of_reach(self) -> None:
        self.use_nodes(nodes={"update": True})
        self.assertEqual((await self.get("/pg/nodes/2/edit")).status_code, 403)
        await self.post("/pg/nodes/2/edit", {**FORM, "name": "NL"})
        self.assertEqual(self.panel.edits(), [])

    async def test_a_role_without_the_nodes_page_reaches_nothing(self) -> None:
        self.use_role({"users": {"read": True}, "cores": {"read_simple": True}})
        self.panel.__class__ = RoleNodePanel
        for path in ("/pg/nodes/new", "/pg/nodes/1/edit"):
            self.assertNotEqual((await self.get(path)).status_code, 200)
