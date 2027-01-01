"""The full PasarGuard host form and the inbound list: what is sent, and who may send it."""

from __future__ import annotations

from typing import Any
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from app.services.pasarguard import PasarGuardError
from app.services.pg_host_form import (
    DROP_INVALID_LABEL,
    DROP_INVALID_MARKER,
    INVALID_SETTINGS,
    host_changes,
    host_create_payload,
    host_edit_payload,
)
from app.services.pg_inbound_list import InboundRow, load_inbounds
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import ListingPanel, PgRoleCase
from tests.test_pg_write_routes_authz import RecordingPanel

HOST = {
    "id": 1, "remark": "DE {USERNAME}", "address": ["b.example.com", "a.example.com"], "port": 443,
    "inbound_tag": "vless", "priority": 3, "status": ["active"], "sni": ["s.example.com"], "host": None,
    "path": "/ws", "security": "tls", "alpn": ["h2"], "fingerprint": "chrome", "allowinsecure": None,
    "use_sni_as_host": False, "random_user_agent": True, "is_disabled": True, "future_field": {"a": 1},
    "transport_settings": {"xhttp_settings": {"mode": "auto", "xmux": {"maxConcurrency": "8"}}, "tcp_settings": None},
}
BASIC = {"remark": "DE {USERNAME}", "address": "a.example.com,b.example.com", "port": "443", "inbound_tag": "vless",
         "priority": "3"}
# The edit form exactly as it opens for HOST.
UNCHANGED = {**BASIC, "full_form": "1", "status_active": "1", "sni": "s.example.com", "http_host": "", "path": "/ws",
             "security": "tls", "alpn_h2": "1", "fingerprint": "chrome", "random_user_agent": "1",
             "xhttp_mode": "auto", "websocket_heartbeat": ""}
BASIC_KEYS = {"remark", "address", "inbound_tag", "priority", "port"}


def changed(**fields: str) -> dict[str, Any]:
    """The advanced terms an edit sends for ``fields``; an empty text unticks a box."""
    form = {key: value for key, value in {**UNCHANGED, **fields}.items() if value or not key.startswith(BOXES)}
    return {key: value for key, value in host_changes(form, HOST).items() if key not in BASIC_KEYS}


BOXES = ("status_", "alpn_", "random_", "use_", "allow", "grpc_", "tcp_")


class HostPayloadTests(TestCase):
    def test_an_untouched_form_writes_the_host_back_as_it_was(self) -> None:
        self.assertEqual(changed(), {})
        sent = host_edit_payload(HOST, host_changes(UNCHANGED, HOST))
        self.assertEqual({**sent, "address": set(sent["address"])},
                         {**{k: v for k, v in HOST.items() if k != "id"}, "address": set(HOST["address"])})

    def test_every_setting_can_be_changed_and_cleared(self) -> None:
        self.assertEqual(changed(security="none", fingerprint="", path="", sni="x.example.com؛y.example.com",
                                 http_host="h.example.com", alpn_h2="", alpn_h3="1", status_active="",
                                 random_user_agent="", allowinsecure="1"),
                         {"security": "none", "fingerprint": "", "path": None, "host": ["h.example.com"],
                          "sni": ["x.example.com", "y.example.com"], "alpn": ["h3"], "status": [],
                          "random_user_agent": False, "allowinsecure": True})

    def test_a_transport_change_keeps_the_rest_of_the_transport(self) -> None:
        self.assertEqual(changed(xhttp_mode="", grpc_multi_mode="1", websocket_heartbeat="30", tcp_http_header="1"), {
            "transport_settings": {
                "xhttp_settings": {"mode": None, "xmux": {"maxConcurrency": "8"}},
                "grpc_settings": {"multi_mode": True}, "websocket_settings": {"heartbeatPeriod": 30},
                "tcp_settings": {"header": "http"},
            }})

    def test_a_new_host_is_on_and_carries_only_what_was_chosen(self) -> None:
        self.assertEqual(host_create_payload({**BASIC, "full_form": "1", "port": "", "security": "tls",
                                              "status_on_hold": "1"}),
                         {"remark": "DE {USERNAME}", "address": ["a.example.com", "b.example.com"],
                          "inbound_tag": "vless", "priority": 3, "security": "tls", "status": ["on_hold"],
                          "is_disabled": False})

    def test_invalid_values_are_refused(self) -> None:
        for bad in ({"remark": ""}, {"address": " , "}, {"port": "0"}, {"port": "70000"}, {"port": "x"},
                    {"priority": "x"}, {"priority": "99999999999"}, {"security": "reality"}, {"fingerprint": "ie6"},
                    {"xhttp_mode": "fast"}, {"websocket_heartbeat": "-1"}, {"path": "x" * 257},
                    {"sni": "x" * 1001}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                changed(**bad)


class HostCalls:
    async def get_host(self, host_id: int, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {**HOST, "id": host_id, "remark": "<b>DE</b>"}

    async def get_inbounds(self) -> list[str]:
        return ["vless", "trojan"]

    async def modify_host(self, host_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self.__dict__.setdefault("sent", []).append((host_id, payload))
        return {}

    async def create_host(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.__dict__.setdefault("sent", []).append((None, payload))
        return {}

    def sent_bodies(self) -> list[tuple[int | None, dict[str, Any]]]:
        return self.__dict__.get("sent", [])


class OwnerHostPanel(HostCalls, RecordingPanel):
    pass


class RoleHostPanel(HostCalls, ListingPanel):
    pass


class OwnerHostFormTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(OwnerHostPanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_the_form_opens_with_the_live_host_escaped(self) -> None:
        page = await self.get_page("/pg/hosts/1/edit")
        self.assertEqual(page.status_code, 200)
        self.assertIn('value="&lt;b&gt;DE&lt;/b&gt;"', page.text)
        self.assertIn('value="a.example.com,b.example.com"', page.text)

    async def test_an_edit_and_a_new_host_reach_the_panel(self) -> None:
        self.assertIn("ok", await self.post("/pg/hosts/1/edit", {**UNCHANGED, "sni": ""}))
        self.assertIn("ok", await self.post("/pg/hosts", UNCHANGED))
        (host_id, edited), (_none, created) = self.panel.sent_bodies()
        self.assertEqual((host_id, edited["sni"], edited["path"], edited["future_field"]), (1, [], "/ws", {"a": 1}))
        self.assertEqual((created["path"], created["is_disabled"]), ("/ws", False))

    async def test_an_inbound_the_panel_does_not_list_is_refused(self) -> None:
        self.assertIn("err", await self.post("/pg/hosts/1/edit", {**UNCHANGED, "inbound_tag": "other"}))
        self.assertEqual(self.panel.sent_bodies(), [])


class RefusedSettingsPanel(OwnerHostPanel):
    """PasarGuard 6 with a host whose stored FinalMask it no longer reads."""

    async def get_host(self, host_id: int, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        host = await super().get_host(host_id)
        return {**host, "final_mask_settings": None, INVALID_SETTINGS: ["final_mask_settings", "<new>"]}


class RefusedSettingsTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(RefusedSettingsPanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_the_form_names_the_settings_that_a_save_erases(self) -> None:
        page = await self.get_page("/pg/hosts/1/edit")
        self.assertIn("FinalMask", page.text)
        self.assertIn("&lt;new&gt;", page.text)
        self.assertIn(f'name="{DROP_INVALID_MARKER}"', page.text)

    async def test_nothing_is_written_until_the_loss_is_accepted(self) -> None:
        self.assertIn("err", await self.post("/pg/hosts/1/edit", UNCHANGED))
        self.assertEqual(self.panel.sent_bodies(), [])
        self.assertIn("ok", await self.post("/pg/hosts/1/edit", {**UNCHANGED, DROP_INVALID_MARKER: "1"}))
        ((_host_id, sent),) = self.panel.sent_bodies()
        self.assertNotIn(INVALID_SETTINGS, sent)

    async def test_a_readable_host_has_no_such_question(self) -> None:
        self.use_platform_account(OwnerHostPanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})
        self.assertNotIn(DROP_INVALID_LABEL, (await self.get_page("/pg/hosts/1/edit")).text)


class RoleHostFormTests(PgRoleCase):
    def use_hosts(self, **actions: bool) -> None:
        self.use_role({"hosts": {"read": True, **actions}})
        self.panel.__class__ = RoleHostPanel

    async def test_without_the_action_neither_form_nor_save_is_open(self) -> None:
        self.use_hosts()
        for path in ("/pg/hosts/new", "/pg/hosts/1/edit"):
            self.assertEqual((await self.get(path)).status_code, 403, path)
        await self.post("/pg/hosts", UNCHANGED)
        await self.post("/pg/hosts/1/edit", UNCHANGED)
        self.assertEqual(self.panel.sent_bodies(), [])

    async def test_a_host_the_account_does_not_list_is_closed(self) -> None:
        self.use_hosts(update=True)
        self.assertEqual((await self.get("/pg/hosts/1/edit")).status_code, 200)
        self.assertEqual((await self.get("/pg/hosts/99/edit")).status_code, 403)
        await self.post("/pg/hosts/99/edit", UNCHANGED)
        self.assertEqual(self.panel.sent_bodies(), [])


class InboundListTests(IsolatedAsyncioTestCase):
    async def test_details_are_joined_by_tag_and_optional(self) -> None:
        client = AsyncMock()
        client.get_inbounds.return_value = ["a", "b"]
        client.get_inbounds_details.return_value = [
            {"tag": "a", "protocol": "vless", "network": "tcp", "security": "none", "fingerprint": None}]
        self.assertEqual(await load_inbounds(client), [InboundRow("a", "vless", "tcp"), InboundRow("b")])
        client.get_inbounds_details.side_effect = PasarGuardError("not found", status_code=404)
        self.assertEqual(await load_inbounds(client), [InboundRow("a"), InboundRow("b")])
