"""Device (HWID) limits reach PasarGuard with the meaning the operator chose.

PasarGuard reads a missing ``hwid_limit`` as "inherit the fallback", ``0`` as "no device
check" and ``n`` as a cap. These tests pin each of the three states end to end: parsing,
payloads, the quota pre-check and the panel user edit form.
"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

from app.services.device_limit import (
    HWID_LIMIT_MAX,
    PANEL_DEFAULT,
    UNLIMITED_DEVICES,
    DeviceLimit,
    DeviceLimitWrite,
    HwidPolicy,
    device_limit_edit,
    device_limit_from_panel,
    device_limit_label,
    device_limit_write,
    parse_device_limit_text,
)
from app.services.pasarguard import build_user_create_payload, build_user_modify_payload
from app.services.pg_quota import PgQuotaError, assert_can_create_user, assert_can_modify_user
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

STAFF = {"role": "reseller", "pg_admin_username": "shop"}
OWNER_WITH_PG = {**OWNER_SESSION, "pg_permissions": ["pg_users"]}
ALL_ACTIONS = {"create": True, "read": True, "update": True, "delete": True}


class ParseDeviceLimitTextTests(unittest.TestCase):
    def test_empty_field_means_panel_default(self) -> None:
        for raw in ("", "  ", None):
            with self.subTest(raw=raw):
                self.assertEqual(parse_device_limit_text(raw), PANEL_DEFAULT)

    def test_zero_means_unlimited_not_panel_default(self) -> None:
        for raw in ("0", "۰", "0.0"):
            with self.subTest(raw=raw):
                limit = parse_device_limit_text(raw)
                self.assertIs(limit.policy, HwidPolicy.UNLIMITED)
                self.assertEqual(limit.panel_value, 0)

    def test_positive_number_is_a_cap(self) -> None:
        self.assertEqual(parse_device_limit_text("۳").panel_value, 3)
        self.assertEqual(parse_device_limit_text(str(HWID_LIMIT_MAX)).limit, HWID_LIMIT_MAX)

    def test_invalid_text_is_refused(self) -> None:
        for raw in ("-1", "2.5", "abc", "1e2", str(HWID_LIMIT_MAX + 1), "nan", "inf", "1,5x"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_device_limit_text(raw)

    def test_limit_policy_requires_a_positive_integer(self) -> None:
        for value in (0, -1, True, 2.0, None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    DeviceLimit(HwidPolicy.LIMIT, value)  # type: ignore[arg-type]  # hostile input on purpose
        with self.assertRaises(ValueError):
            DeviceLimit(HwidPolicy.PANEL, 2)

    def test_labels(self) -> None:
        self.assertEqual(device_limit_label(PANEL_DEFAULT), "پیش‌فرض پنل")
        self.assertEqual(device_limit_label(UNLIMITED_DEVICES), "نامحدود")
        self.assertEqual(device_limit_label(DeviceLimit(HwidPolicy.LIMIT, 2)), "۲ دستگاه")


class PanelValueTests(unittest.TestCase):
    def test_panel_values_map_to_the_three_states(self) -> None:
        self.assertEqual(device_limit_from_panel(None), PANEL_DEFAULT)
        self.assertEqual(device_limit_from_panel(0), UNLIMITED_DEVICES)
        self.assertEqual(device_limit_from_panel(4), DeviceLimit(HwidPolicy.LIMIT, 4))
        self.assertEqual(device_limit_from_panel(500).limit, 500)

    def test_garbage_from_the_panel_never_raises(self) -> None:
        for value in (True, -3, "2", float("nan"), 2.5, {}):
            with self.subTest(value=value):
                self.assertEqual(device_limit_from_panel(value), PANEL_DEFAULT)


class DeviceLimitWriteTests(unittest.TestCase):
    def test_unchanged_value_sends_nothing(self) -> None:
        self.assertIsNone(device_limit_write(UNLIMITED_DEVICES, 0))
        self.assertIsNone(device_limit_write(PANEL_DEFAULT, None))
        self.assertIsNone(device_limit_write(DeviceLimit(HwidPolicy.LIMIT, 2), 2))

    def test_back_to_panel_default_clears_the_user_value(self) -> None:
        self.assertEqual(device_limit_write(PANEL_DEFAULT, 3), DeviceLimitWrite(None, True))

    def test_unlimited_and_caps_are_sent_as_numbers(self) -> None:
        self.assertEqual(device_limit_write(UNLIMITED_DEVICES, None), DeviceLimitWrite(0, False))
        self.assertEqual(device_limit_write(DeviceLimit(HwidPolicy.LIMIT, 2), 0), DeviceLimitWrite(2, False))

    def test_untouched_prefill_outside_the_input_range_does_not_block_an_edit(self) -> None:
        self.assertIsNone(device_limit_edit("500", 500))
        with self.assertRaises(ValueError):
            device_limit_edit("501", 500)


class PayloadTests(unittest.TestCase):
    def test_create_sends_zero_as_unlimited(self) -> None:
        payload = build_user_create_payload(username="u1", group_ids=[1], hwid_limit=0)
        self.assertEqual(payload["hwid_limit"], 0)

    def test_create_omits_the_field_for_panel_default(self) -> None:
        self.assertNotIn("hwid_limit", build_user_create_payload(username="u1", group_ids=[1]))

    def test_modify_distinguishes_keep_clear_and_set(self) -> None:
        self.assertNotIn("hwid_limit", build_user_modify_payload(data_limit=1))
        self.assertIsNone(build_user_modify_payload(clear_hwid_limit=True)["hwid_limit"])
        self.assertEqual(build_user_modify_payload(hwid_limit=0)["hwid_limit"], 0)
        self.assertEqual(build_user_modify_payload(hwid_limit=2)["hwid_limit"], 2)

    def test_builders_refuse_invalid_values(self) -> None:
        for value in (-1, True, 2.0):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    build_user_create_payload(username="u1", hwid_limit=value)  # type: ignore[arg-type]  # hostile input on purpose
                with self.assertRaises(ValueError):
                    build_user_modify_payload(hwid_limit=value)  # type: ignore[arg-type]  # hostile input on purpose
        with self.assertRaises(ValueError):
            build_user_modify_payload(hwid_limit=2, clear_hwid_limit=True)


class QuotaZeroIsUnlimitedTests(unittest.TestCase):
    def _run(self, coro_factory, limits: dict, hwid_mode: str = "disabled") -> bool:
        admin = {"username": "shop", "status": "active", "total_users": 0}
        role = {"id": 5, "is_owner": False, "limits": limits, "hwid": {"mode": hwid_mode}}
        with patch("app.services.pg_quota._load_admin_and_role", new=AsyncMock(return_value=(admin, role))):
            try:
                asyncio.run(coro_factory())
            except PgQuotaError:
                return False
        return True

    def test_role_maximum_refuses_unlimited_devices_on_create_and_edit(self) -> None:
        limits = {"max_hwid_per_user": 3}
        self.assertFalse(self._run(lambda: assert_can_create_user(STAFF, hwid_limit=0), limits))
        self.assertFalse(self._run(lambda: assert_can_modify_user(
            STAFF, hwid_limit=0, data_limit_changed=False, expire_changed=False), limits))

    def test_role_minimum_refuses_unlimited_devices_like_pasarguard(self) -> None:
        self.assertFalse(self._run(lambda: assert_can_create_user(STAFF, hwid_limit=0), {"min_hwid_per_user": 2}))

    def test_unlimited_devices_pass_without_role_bounds(self) -> None:
        self.assertTrue(self._run(lambda: assert_can_create_user(STAFF, hwid_limit=0), {}))

    def test_clearing_checks_the_role_fallback(self) -> None:
        limits = {"max_hwid_per_user": 3}

        def clear():
            return assert_can_modify_user(STAFF, hwid_limit=None, data_limit_changed=False, expire_changed=False)

        admin = {"username": "shop", "status": "active"}
        role = {"is_owner": False, "limits": limits, "hwid": {"mode": "override", "fallback_limit": 5}}
        with patch("app.services.pg_quota._load_admin_and_role", new=AsyncMock(return_value=(admin, role))):
            with self.assertRaises(PgQuotaError):
                asyncio.run(clear())


class PanelUserEditDeviceLimitTests(RoutesHarness):
    """The edit form sends a device limit only when the operator changed it."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg = AsyncMock()
        self.pg.modify_user_by_id = AsyncMock(return_value={})
        self.current = {"id": 9, "username": "u9", "status": "active", "hwid_limit": 0, "data_limit": 0}
        self.gate = AsyncMock()
        for target, value in (
            ("app.api.pg_page_common.staff_user_actions", lambda _staff: ALL_ACTIONS),
            ("app.api.pg_user_pages.staff_user_actions", lambda _staff: ALL_ACTIONS),
            ("app.services.pg_user_write.staff_user_actions", lambda _staff: ALL_ACTIONS),
            ("app.services.authz.can_pg_page", lambda *_a, **_k: True),
            ("app.api.pg_user_pages._assert_owned_user", AsyncMock(side_effect=lambda *_a, **_k: dict(self.current))),
            ("app.api.pg_page_common._staff_pg", AsyncMock(return_value=(self.pg, True))),
            ("app.api.pg_user_pages._staff_pg", AsyncMock(return_value=(self.pg, True))),
            ("app.api.pg_catalog_pages._staff_pg", AsyncMock(return_value=(self.pg, True))),
            ("app.api.pg_node_pages._staff_pg", AsyncMock(return_value=(self.pg, True))),
            ("app.services.pg_user_write.filter_groups", AsyncMock(return_value=[])),
            ("app.services.pg_user_write.assert_provision_modify", self.gate),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def edit(self, hwid_text: str):
        cookie = f"session={self.signer.dumps(OWNER_WITH_PG)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(
            "/pg/users/9/edit", headers=headers,
            data={"data_limit_gb": "10", "duration_days": "30", "hwid_limit": hwid_text},
        )

    def sent_payload(self) -> dict:
        self.pg.modify_user_by_id.assert_awaited_once()
        return self.pg.modify_user_by_id.await_args.args[1]

    async def test_saving_other_fields_keeps_an_unlimited_device_limit(self) -> None:
        response = await self.edit("0")
        self.assertEqual(response.status_code, 303)
        self.assertNotIn("hwid_limit", self.sent_payload())
        self.assertFalse(self.gate.await_args.kwargs["hwid_changed"])

    async def test_emptying_the_field_returns_the_user_to_the_panel_default(self) -> None:
        await self.edit("")
        self.assertIn("hwid_limit", self.sent_payload())
        self.assertIsNone(self.sent_payload()["hwid_limit"])

    async def test_new_cap_is_sent(self) -> None:
        await self.edit("۲")
        self.assertEqual(self.sent_payload()["hwid_limit"], 2)
        self.assertEqual(self.gate.await_args.kwargs["hwid_limit"], 2)
        self.assertTrue(self.gate.await_args.kwargs["hwid_changed"])

    async def test_invalid_device_text_changes_nothing(self) -> None:
        response = await self.edit("-4")
        self.assertIn("err=", unquote(response.headers.get("location", "")))
        self.pg.modify_user_by_id.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
