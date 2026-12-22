"""The registered devices of a PasarGuard user: list them, remove one, remove all.

A device is addressed by its row number, not by the identifier the customer's app sends: that identifier is looked up
in the user's own live list, so a request can only name a device this user has.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.device_limit import device_limit_from_panel, device_limit_label
from app.services.pasarguard import PasarGuardError, as_list

DEVICE_GONE = "این دستگاه دیگر ثبت نیست"
SHOWN_DEVICES = 100
SHORT_HWID = 8
HTTP_NOT_FOUND = 404


@dataclass(frozen=True, slots=True)
class RegisteredDevice:
    id: int
    hwid: str
    name: str
    system: str
    last_used_at: Any

    @property
    def short_hwid(self) -> str:
        return self.hwid if len(self.hwid) <= SHORT_HWID else f"{self.hwid[:SHORT_HWID]}…"


@dataclass(frozen=True, slots=True)
class UserDevices:
    user_id: int
    username: str
    limit_label: str
    devices: list[RegisteredDevice]
    count: int


def _device(row: Mapping[str, Any]) -> RegisteredDevice:
    system = " ".join(str(row.get(key) or "").strip() for key in ("device_os", "os_version")).strip()
    model = str(row.get("device_model") or "").strip()
    return RegisteredDevice(
        id=int(row.get("id") or 0),
        hwid=str(row.get("hwid") or ""),
        name=model or system or "دستگاه بی‌نام",
        system=system if model else "",
        last_used_at=row.get("last_used_at") or row.get("created_at"),
    )


async def _registered(client: Any, user_id: int) -> list[RegisteredDevice]:
    return [_device(row) for row in as_list(await client.get_user_hwids(user_id), "hwids")]


async def load_user_devices(client: Any, user: Mapping[str, Any]) -> UserDevices:
    user_id = int(user["id"])
    devices = await _registered(client, user_id)
    return UserDevices(
        user_id=user_id,
        username=str(user.get("username") or user_id),
        limit_label=device_limit_label(device_limit_from_panel(user.get("hwid_limit"))),
        devices=devices[:SHOWN_DEVICES],
        count=len(devices),
    )


async def remove_device(client: Any, user_id: int, device_id: int) -> RegisteredDevice:
    """Remove one device; ``ValueError`` when this user has no such device any more."""
    device = next((row for row in await _registered(client, user_id) if row.id == device_id and row.hwid), None)
    if device is None:
        raise ValueError(DEVICE_GONE)
    try:
        await client.delete_user_hwid(user_id, device.hwid)
    except PasarGuardError as exc:
        if exc.status_code == HTTP_NOT_FOUND:
            raise ValueError(DEVICE_GONE) from exc
        raise
    return device
