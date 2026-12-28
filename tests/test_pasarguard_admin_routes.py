"""Admin calls reach the right admin on PasarGuard 5 (names in the path) and PasarGuard 6 (ids in the path)."""

from __future__ import annotations

import re
import unittest
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import unquote

from app.services.pasarguard import PasarGuardClient, PasarGuardError

ADMIN_ROUTE = re.compile(r"/api/admin/(?:(by-id|by-username)/)?([^/]+)(/reset|/usage)?")
BYSTANDER_ID = 123
Write = Callable[[PasarGuardClient, str], Awaitable[Any]]
WRITES: dict[str, Write] = {
    "modify": lambda client, name: client.modify_admin(name, {"note": "x"}),
    "reset": lambda client, name: client.reset_admin_usage(name),
    "delete": lambda client, name: client.delete_admin(name),
}


class VersionedPanel:
    """The admin routes of one PasarGuard major version; ``reached`` lists the ids that were served."""

    def __init__(self, major: int, admins: dict[int, str]) -> None:
        self.major, self.admins, self.reached = major, admins, []

    async def request(self, _method: str, path: str, **_kwargs: Any) -> dict[str, Any]:
        kind, segment, _action = ADMIN_ROUTE.fullmatch(path).groups()
        segment = unquote(segment)
        if kind == "by-id" or (kind is None and self.major >= 6):
            if not segment.isdigit():
                raise PasarGuardError("Input should be a valid integer", 422)
            admin_id = int(segment)
        else:
            admin_id = next((key for key, name in self.admins.items() if name == segment), 0)
        if admin_id not in self.admins:
            raise PasarGuardError("Admin not found", 404)
        self.reached.append(admin_id)
        return {"id": admin_id, "username": self.admins[admin_id]}


def client_for(panel: VersionedPanel, looked_up: dict[str, Any]) -> PasarGuardClient:
    client = PasarGuardClient.__new__(PasarGuardClient)
    client.get_admin = AsyncMock(return_value=looked_up)
    client.request = panel.request
    return client


class AdminRoutesOnBothVersionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_call_reaches_the_named_admin(self) -> None:
        calls = {**WRITES, "usage": lambda client, name: client.get_admin_usage(name, period="day")}
        for major in (5, 6):
            for name in ("ali", str(BYSTANDER_ID)):
                for action, call in calls.items():
                    with self.subTest(major=major, name=name, action=action):
                        panel = VersionedPanel(major, {7: name, BYSTANDER_ID: "bystander"})
                        await call(client_for(panel, {"id": 7, "username": name}), name)
                        self.assertEqual(panel.reached, [7])

    async def test_a_vanished_admin_with_a_numeric_name_never_hits_the_admin_with_that_id(self) -> None:
        for major in (5, 6):
            for action, write in WRITES.items():
                with self.subTest(major=major, action=action):
                    panel = VersionedPanel(major, {BYSTANDER_ID: "bystander"})
                    name = str(BYSTANDER_ID)
                    with self.assertRaises(PasarGuardError) as caught:
                        await write(client_for(panel, {"id": 7, "username": name}), name)
                    self.assertEqual(caught.exception.status_code, 404)
                    self.assertEqual(panel.reached, [])


if __name__ == "__main__":
    unittest.main()
