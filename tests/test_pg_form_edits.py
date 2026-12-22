"""Saving a PasarGuard form writes only what the operator changed, and sends what the panel requires."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import unquote

from app.services.pasarguard import build_user_modify_payload
from app.services.payg_gate import service_edit_changes
from app.services.pg_host_form import host_edit_payload
from app.services.pg_node_form import node_create_payload
from app.services.pg_user_edit import billed_user, days_prefill, edited_group_ids, read_quota_edit, volume_prefill
from tests.test_device_limit import PanelUserEditDeviceLimitTests as _EditRoutes
from tests.test_pg_role_page_access import HOST, ListingPanel, PgRoleCase

NOW = int(time.time())
DAY = 86400
GB = 1024**3


def _in_days(days: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _as_filled(user: dict[str, Any], **typed: str) -> dict[str, str]:
    """The edit form as the browser posts it: filled from ``user``, then ``typed`` over it."""
    form = {"data_limit_gb": volume_prefill(user), "duration_days": days_prefill(user)}
    return {**form, **{f"{name}_was": value for name, value in form.items()}, **typed}


class QuotaEditTests(unittest.TestCase):
    ACTIVE = {"id": 9, "status": "active", "expire": _in_days(5.4), "data_limit": 1_234_567_890}
    EXPIRED = {"id": 9, "status": "expired", "expire": _in_days(-3), "data_limit": GB}
    ON_HOLD = {"id": 9, "status": "on_hold", "expire": None, "on_hold_expire_duration": 30 * DAY, "data_limit": GB}

    def test_saving_an_untouched_form_moves_neither_expiry_nor_volume(self) -> None:
        for user in (self.ACTIVE, self.EXPIRED, self.ON_HOLD, {"id": 1, "status": "active"}):
            with self.subTest(status=user["status"]):
                edit = read_quota_edit(_as_filled(user), user, now_ts=NOW)
                self.assertFalse(edit.data_limit_changed or edit.expire_changed)

    def test_a_form_opened_yesterday_does_not_extend_the_user_by_a_day(self) -> None:
        form = _as_filled(self.ACTIVE, duration_days="7", duration_days_was="7")
        self.assertIsNone(read_quota_edit(form, self.ACTIVE, now_ts=NOW).expire_ts)

    def test_an_expired_user_is_not_shown_as_zero_days(self) -> None:
        self.assertEqual(days_prefill(self.EXPIRED), "")

    def test_typed_values_are_written(self) -> None:
        edit = read_quota_edit(_as_filled(self.ACTIVE, duration_days="۳۰", data_limit_gb="2"), self.ACTIVE, now_ts=NOW)
        self.assertEqual((edit.expire_ts, edit.data_limit), (NOW + 30 * DAY, 2 * GB))

    def test_zero_or_an_emptied_field_removes_the_limit(self) -> None:
        for text in ("", "0"):
            edit = read_quota_edit(
                _as_filled(self.ACTIVE, duration_days=text, data_limit_gb=text), self.ACTIVE, now_ts=NOW)
            self.assertEqual((edit.expire_ts, edit.data_limit), (0, 0))

    def test_out_of_range_values_are_refused(self) -> None:
        for field in ("data_limit_gb", "duration_days"):
            for text in ("-1", "nan", "inf", "1e30", "abc"):
                with self.subTest(field=field, text=text), self.assertRaises(ValueError):
                    read_quota_edit(_as_filled(self.ACTIVE, **{field: text}), self.ACTIVE, now_ts=NOW)

    def test_a_waiting_user_cannot_be_saved_without_a_period(self) -> None:
        with self.assertRaises(ValueError):
            read_quota_edit(_as_filled(self.ON_HOLD, duration_days="0"), self.ON_HOLD, now_ts=NOW)

    def test_days_added_to_a_waiting_user_are_charged(self) -> None:
        billed = billed_user(self.ON_HOLD, now_ts=NOW)
        changes = service_edit_changes(renew=False, current_limit=GB, new_limit=None, current_expire=billed["expire"],
                                       new_expire=NOW + 40 * DAY, reset=False, now_ts=NOW)
        self.assertEqual([change.days for change in changes], [10])


class ModifyPayloadTests(unittest.TestCase):
    def test_a_waiting_user_keeps_waiting_for_its_new_period(self) -> None:
        payload = build_user_modify_payload(expire_ts=int(time.time()) + 40 * DAY, status="on_hold")
        self.assertEqual(payload, {"status": "on_hold", "expire": 0, "on_hold_expire_duration": 40 * DAY})

    def test_on_hold_is_not_sent_without_its_period(self) -> None:
        self.assertEqual(build_user_modify_payload(group_ids=[1], status="on_hold"), {"group_ids": [1]})

    def test_only_the_quota_that_ran_out_revives_a_user(self) -> None:
        self.assertNotIn("status", build_user_modify_payload(data_limit=GB, status="expired"))
        self.assertNotIn("status", build_user_modify_payload(expire_ts=NOW + DAY, status="limited"))

    def test_unchanged_groups_are_not_written(self) -> None:
        self.assertIsNone(edited_group_ids([2, 1], current=[1, 2, 7], visible={1, 2, 3}))
        self.assertEqual(edited_group_ids([1], current=[1, 2], visible={1, 2}), [1])


class UntouchedEditRouteTests(_EditRoutes):
    """The route itself, with the form filled from an expiring user."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.current.update(expire=_in_days(5.4), data_limit=1_234_567_890, status="active")

    async def test_nothing_is_written_when_nothing_changed(self) -> None:
        cookie = f"session={self.signer.dumps(self._session())}; csrf=token"
        response = await self.client.post(
            "/pg/users/9/edit", headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
            data={**_as_filled(self.current), "hwid_limit": "0"})
        self.assertIn("ok=", response.headers["location"])
        self.pg.modify_user_by_id.assert_not_awaited()

    @staticmethod
    def _session() -> dict[str, Any]:
        from tests.test_device_limit import OWNER_WITH_PG
        return OWNER_WITH_PG


FULL_HOST = {
    **HOST, "sni": ["cdn.example.com"], "host": ["front.example.com"], "path": "/ws", "security": "tls",
    "alpn": ["h2"], "fingerprint": "chrome", "is_disabled": True, "priority": 3, "future_field": {"a": 1},
    "mux_settings": {"xray": {"enabled": True, "xudpConcurrency": 8, "xudpProxyUDP443": "allow"}},
}


class HostPanel(ListingPanel):
    async def get_host(self, _host_id: int, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return dict(FULL_HOST)


class HostEditTests(PgRoleCase):
    async def test_an_edit_keeps_every_setting_the_form_does_not_show(self) -> None:
        self.use_role({"hosts": {"read": True, "update": True}})
        self.panel.__class__ = HostPanel
        self.panel.modify_host = AsyncMock(return_value={})
        await self.post("/pg/hosts/1/edit", {"remark": "renamed", "address": "b.example.com", "port": "",
                                             "inbound_tag": "vless", "priority": "5"})
        host_id, sent = self.panel.modify_host.await_args.args
        self.assertEqual(host_id, 1)
        for key in ("sni", "host", "path", "security", "alpn", "fingerprint", "is_disabled", "future_field"):
            self.assertEqual(sent[key], FULL_HOST[key], key)
        self.assertEqual((sent["remark"], sent["address"], sent["priority"], sent["port"]),
                         ("renamed", ["b.example.com"], 5, None))

    def test_mux_settings_are_sent_under_the_names_pasarguard_reads(self) -> None:
        xray = host_edit_payload(FULL_HOST, {})["mux_settings"]["xray"]
        self.assertEqual(xray, {"enabled": True, "xudp_concurrency": 8, "xudp_proxy_udp_443": "allow"})


NODE_FORM = {"name": "DE", "address": "192.0.2.1", "port": "", "connection_type": "rest", "core_config_id": "1",
             "api_key": "6f1c", "server_ca": "-----BEGIN CERTIFICATE-----"}


class NodeCreateTests(PgRoleCase):
    async def test_the_node_is_created_with_the_keep_alive_the_panel_requires(self) -> None:
        self.use_role({"nodes": {"read": True, "create": True}})
        self.panel.create_node = AsyncMock(return_value={"id": 1})
        await self.post("/pg/nodes", NODE_FORM)
        self.assertGreater(self.panel.create_node.await_args.args[0]["keep_alive"], 0)

    async def test_missing_fields_are_named_and_nothing_is_sent(self) -> None:
        self.use_role({"nodes": {"read": True, "create": True}})
        response = await self.post("/pg/nodes", {**NODE_FORM, "api_key": "", "core_config_id": ""})
        message = unquote(response.headers["location"])
        self.assertIn("API Key", message)
        self.assertIn("هسته", message)
        self.assertEqual(self.panel.writes, [])

    def test_a_port_outside_the_range_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            node_create_payload({**NODE_FORM, "port": "70000"})


del _EditRoutes


if __name__ == "__main__":
    unittest.main()
