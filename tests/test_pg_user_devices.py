"""Registered devices of a PasarGuard user: the role's ``hwids`` permissions decide, and only a device from the user's
own live list can be removed."""

from __future__ import annotations

from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import ShopStaffAction
from app.services.pasarguard import PasarGuardClient, PasarGuardError
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import SHOP_USER, PgRoleCase, RolePanel
from tests.test_pg_write_routes_authz import RecordingPanel

DEVICES = [
    {"id": 11, "hwid": "abc/def?0123456789", "device_os": "Android", "os_version": "15",
     "device_model": "<b>Pixel</b>", "last_used_at": "2026-12-01T10:00:00Z", "created_at": "2026-11-01T10:00:00Z"},
    {"id": 12, "hwid": "second", "device_os": None, "os_version": None, "device_model": None,
     "last_used_at": None, "created_at": "2026-11-01T10:00:00Z"},
]


class DeviceCalls:
    delete_error: PasarGuardError | None = None

    def device_calls(self) -> list[tuple[Any, ...]]:
        return self.__dict__.setdefault("calls", [])

    async def get_user_hwids(self, user_id: int) -> dict[str, Any]:
        self.device_calls().append(("read", user_id))
        return {"hwids": DEVICES, "count": len(DEVICES)}

    async def delete_user_hwid(self, user_id: int, hwid: str) -> None:
        if self.delete_error:
            raise self.delete_error
        self.device_calls().append(("delete", user_id, hwid))

    async def reset_user_hwids(self, user_id: int) -> dict[str, Any]:
        self.device_calls().append(("reset", user_id))
        return {}

    def removed(self) -> list[tuple[Any, ...]]:
        return [call for call in self.device_calls() if call[0] != "read"]


class OwnerDevicePanel(DeviceCalls, RecordingPanel):
    async def get_user_by_id(self, user_id: int, **_kwargs: Any) -> dict[str, Any]:
        return {"id": user_id, "username": "u7", "hwid_limit": 2, "admin": {"username": "root"}}


class RoleDevicePanel(DeviceCalls, RolePanel):
    async def get_user_by_id(self, user_id: int, **_kwargs: Any) -> dict[str, Any]:
        return SHOP_USER if user_id == SHOP_USER["id"] else {**SHOP_USER, "id": user_id, "admin": {"username": "rival"}}


class DeviceTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(OwnerDevicePanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_devices_are_listed_escaped_without_their_full_identifier(self) -> None:
        page = await self.get_page("/pg/users/7/devices")
        self.assertEqual(page.status_code, 200)
        self.assertIn("&lt;b&gt;Pixel", page.text)
        self.assertNotIn("abc/def?0123456789", page.text)
        self.assertIn("دستگاه بی‌نام", page.text)
        self.assertIn("۲ دستگاه", page.text)

    async def test_the_users_page_reads_no_device(self) -> None:
        await self.get_page("/pg/users")
        self.assertEqual(self.panel.device_calls(), [])

    async def test_an_empty_template_list_says_whether_it_could_be_read(self) -> None:
        for answer, words in (
            ([], "قالبی برای شما نیست"), (PasarGuardError("down", status_code=503), "قالب‌ها از پاسارگارد خوانده نشد"),
            (PasarGuardError("no", status_code=403), "نقش پاسارگارد شما قالب‌ها را نمی‌بیند"),
        ):
            read = AsyncMock(side_effect=answer) if isinstance(answer, Exception) else AsyncMock(return_value=answer)
            with self.subTest(words=words), patch.object(self.panel, "get_user_templates_simple", read):
                self.assertIn(words, (await self.get_page("/pg/users")).text)

    async def test_the_template_window_is_not_blank_when_the_whole_panel_is_down(self) -> None:
        down = AsyncMock(side_effect=PasarGuardError("down", status_code=503))
        with patch("app.api.pg_user_pages.read_user_page", down):
            self.assertIn("قالب‌ها از پاسارگارد خوانده نشد", (await self.get_page("/pg/users")).text)

    async def test_one_device_is_removed_with_a_reason_and_logged(self) -> None:
        self.assertIn("err", await self.post("/pg/users/7/devices/11/delete", {"reason": ""}))
        self.assertEqual(self.panel.removed(), [])
        self.assertIn("ok", await self.post("/pg/users/7/devices/11/delete", {"reason": "lost phone"}))
        self.assertEqual(self.panel.removed(), [("delete", 7, "abc/def?0123456789")])
        async with self.engine.connect() as conn:
            self.assertEqual(await conn.scalar(select(ShopStaffAction.action)), "pg_device_delete")

    async def test_a_device_of_someone_else_or_already_gone_is_refused(self) -> None:
        self.assertIn("err", await self.post("/pg/users/7/devices/99/delete", {"reason": "lost phone"}))
        self.panel.delete_error = PasarGuardError("HWID not found", status_code=404)
        self.assertIn("err", await self.post("/pg/users/7/devices/11/delete", {"reason": "lost phone"}))
        self.assertEqual(self.panel.removed(), [])

    async def test_all_devices_are_removed_with_a_reason(self) -> None:
        self.assertIn("err", await self.post("/pg/users/7/devices/reset", {}))
        await self.post("/pg/users/7/devices/reset", {"reason": "new phone"})
        self.assertEqual(self.panel.removed(), [("reset", 7)])


class DeviceRoleTests(PgRoleCase):
    REASON = {"reason": "checked by staff"}

    def use_devices(self, **hwids: bool) -> None:
        self.use_role({"users": {"read": True, "update": True, "delete": True}, "hwids": hwids})
        self.panel.__class__ = RoleDevicePanel

    async def remove_everything(self, user_id: int) -> None:
        for path in ("devices/11/delete", "devices/reset"):
            await self.post(f"/pg/users/{user_id}/{path}", self.REASON)

    async def test_without_hwids_read_the_devices_stay_hidden(self) -> None:
        self.use_devices(delete=True)
        self.assertNotIn("/devices", (await self.get("/pg/users")).text)
        self.assertEqual((await self.get("/pg/users/1/devices")).status_code, 403)
        self.assertEqual(self.panel.device_calls(), [])

    async def test_without_hwids_delete_nothing_is_removed(self) -> None:
        self.use_devices(read=True)
        page = await self.get("/pg/users/1/devices")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("<form", page.text)
        await self.remove_everything(1)
        self.assertEqual(self.panel.removed(), [])

    async def test_another_shops_user_is_out_of_reach(self) -> None:
        self.use_devices(read=True, delete=True)
        self.assertEqual((await self.get("/pg/users/2/devices")).status_code, 403)
        await self.remove_everything(2)
        self.assertEqual(self.panel.removed(), [])

    async def test_the_shop_removes_devices_of_its_own_user(self) -> None:
        self.use_devices(read=True, delete=True)
        await self.remove_everything(1)
        self.assertEqual([call[0] for call in self.panel.removed()], ["delete", "reset"])


class DeviceClientTests(IsolatedAsyncioTestCase):
    async def test_a_hostile_identifier_cannot_change_the_request_path(self) -> None:
        client = PasarGuardClient.__new__(PasarGuardClient)
        client.request = AsyncMock(return_value={})
        await client.delete_user_hwid(7, "../../admin?x=1")
        client.request.assert_awaited_once_with("DELETE", "/api/user/7/hwids/..%2F..%2Fadmin%3Fx%3D1")
