"""Deleting a plain admin and moving its users: only on PasarGuard 6, only the platform account, only to an admin
with room, never a shop or a customer's service, and never twice."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import insert, select, update

from app.db.models import ResellerProfile, ShopStaffAction, UserService
from app.services.pasarguard import PasarGuardError
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_admin_edit_pages import FULL, LIMITED_ROLE, SUPPORT_ROLE, AdminPanel, admin

GB = 1024**3
PATH = "/pg/admins/helper/handover"
OWN_USERS_ONLY = {**LIMITED_ROLE, "permissions": {"admins": FULL, "users": {**FULL, "set_owner": {"scope": 1}}}}


class HandoverPanel(AdminPanel):
    """``helper`` (51) owns two users with 3 GB of traffic; ``big`` has room for them and ``small`` has not."""

    def __init__(self, role: dict[str, Any]) -> None:
        super().__init__(role)
        self.version = "6.0.0"
        self.moves: list[tuple[str, int]] = []
        self.error: Exception | None = None
        self.is_deleted_despite_error = False
        self.users = [{"id": 7, "username": "u7", "used_traffic": GB}, {"id": 8, "username": "u8", "used_traffic": 2 * GB}]
        self.admins |= {
            "big": admin("big", SUPPORT_ROLE, id=60, data_limit=10 * GB, used_traffic=GB),
            "small": admin("small", SUPPORT_ROLE, id=61, data_limit=4 * GB, used_traffic=GB),
            "crowded": admin("crowded", {**SUPPORT_ROLE, "limits": {"max_users": 50}}, id=63, total_users=49),
            "raised": admin("raised", {**SUPPORT_ROLE, "limits": {"max_users": 50}}, id=64, total_users=49,
                            permission_overrides={"max_users": 51}),
            "off": admin("off", SUPPORT_ROLE, id=62, status="disabled"),
        }

    async def get_system_stats(self, **_kwargs: Any) -> dict[str, Any]:
        return {"version": self.version}

    async def list_users_of_admin(self, username: str, *, limit: int, offset: int) -> dict[str, Any]:
        owned = self.users if username == "helper" else []
        return {"users": owned[offset:offset + limit], "total": len(owned)}

    async def get_admin_gate(self, username: str) -> tuple[str, dict[str, Any] | None]:
        found = self.admins.get(username)
        return ("ok" if found else "missing"), found

    async def delete_admin_moving_users(self, username: str, target_id: int) -> None:
        self.moves.append((username, target_id))
        if self.error is None or self.is_deleted_despite_error:
            del self.admins[username]
        if self.error:
            raise self.error


class HandoverTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use(OWNER_ROLE)

    def use(self, role: dict[str, Any]) -> None:
        self.panel = HandoverPanel(role)
        self.use_platform_account(self.panel, self.panel.account)

    async def save(self, target: str = "60", reason: str = "left the team") -> str:
        return await self.post(PATH, {"target_id": target, "reason": reason})

    async def refused(self, target: str = "60", **fields: str) -> None:
        self.assertIn("err", await self.save(target, **fields))
        self.assertEqual(self.panel.moves, [])

    async def test_the_window_shows_the_count_and_only_admins_with_room(self) -> None:
        page = (await self.get_page(PATH)).text
        self.assertIn("۲", page)
        offered = {number for number in (1, 2, 51, 52, 53, 60, 61, 62, 63, 64) if f'<option value="{number}"' in page}
        self.assertEqual(offered & {51, 61, 62, 63}, set())
        self.assertLessEqual({60, 64}, offered)

    async def test_the_admin_is_deleted_once_with_its_users_moved_and_logged(self) -> None:
        self.assertIn("ok", await self.save())
        self.assertEqual(self.panel.moves, [("helper", 60)])
        self.assertIn("err", await self.save())
        self.assertEqual(len(self.panel.moves), 1)
        async with self.engine.connect() as conn:
            (logged,) = (await conn.execute(select(ShopStaffAction.action, ShopStaffAction.reason))).all()
        self.assertEqual(logged.action, "pg_admin_delete")
        self.assertIn("big", logged.reason)

    async def test_an_older_or_unknown_panel_deletes_nothing(self) -> None:
        for version in ("5.6.0", None):
            self.panel.version = version
            await self.refused()

    async def test_a_lost_answer_counts_as_done_only_when_the_admin_is_gone(self) -> None:
        self.panel.error = httpx.ReadTimeout("slow")
        self.assertIn("err", await self.save())
        self.panel.is_deleted_despite_error = True
        self.assertIn("ok", await self.save())

    async def test_a_refusal_of_the_panel_is_shown(self) -> None:
        self.panel.error = PasarGuardError("no", 403)
        self.assertIn("err", await self.save())
        self.assertIn("helper", self.panel.admins)

    async def test_bad_targets_and_a_missing_reason_are_refused(self) -> None:
        for target in ("", "x", "51", "61", "62", "63", "999", "٦٠"):
            with self.subTest(target=target):
                await self.refused(target)
        await self.refused(reason="")

    async def test_an_account_that_may_move_only_its_own_users_is_refused(self) -> None:
        self.use(OWN_USERS_ONLY)
        await self.refused()

    async def test_a_customers_service_keeps_the_admin(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(insert(UserService).values(bot_user_id=5, pg_username="U8"))
        await self.refused()

    async def test_a_shops_admin_is_neither_deleted_nor_a_target(self) -> None:
        for name, target in (("helper", "60"), ("big", "60")):
            with self.subTest(shop=name):
                async with self.engine.begin() as conn:
                    await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                                       .values(pg_admin_username=name))
                await self.refused(target)

    async def test_an_admin_without_users_is_left_to_the_plain_deletion(self) -> None:
        self.panel.users = []
        await self.refused()


del PlatformAccountCase
