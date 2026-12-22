"""Editing a PasarGuard admin and moving a user to another admin: only the platform account, only within its own
role, and never an admin or user that belongs to a shop."""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import patch

from sqlalchemy import insert, select, update

from app.db.models import PgAdminSubscription, PgStaffAccess, ResellerProfile, ShopStaffAction, UserService
from app.services.pg_admin_edit import ABOVE_ACCOUNT, NOT_ALLOWED, OWNER_LOCKED, SELF_LOCKED, SHOP_LOCKED
from app.services.pg_admin_visibility import ADMIN_OUT_OF_SCOPE
from app.services.pg_user_owner import LINKED_SERVICE, SHOP_OWNER
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import PgRoleCase
from tests.test_pg_write_routes_authz import RecordingPanel

GB = 1024**3
FULL = {"read": True, "create": True, "update": True, "delete": True, "reset_usage": True}
SUPPORT_ROLE = {"id": 4, "name": "support", "is_owner": False, "permissions": {"users": {"read": {"scope": 1}}}}
SENIOR_ROLE = {"id": 5, "name": "senior", "is_owner": False, "permissions": {"admins": FULL, "users": FULL, "nodes": FULL}}
LIMITED_ROLE = {"id": 9, "name": "manager", "is_owner": False,
                "permissions": {"admins": FULL, "users": {**FULL, "set_owner": True}}}


def admin(username: str, role: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"id": 50, "username": username, "role": role, "status": "active", "data_limit": None, "note": "", **extra}


class AdminPanel(RecordingPanel):
    """A panel seen through one account, with a few admins and one user."""

    def __init__(self, account_role: dict[str, Any], *, data_limit: int | None = None) -> None:
        super().__init__()
        self.account = {"id": 2, "username": "botaccount", "role": account_role, "data_limit": data_limit}
        self.sent: list[tuple[str, Any]] = []
        self.admins = {
            "helper": admin("helper", SUPPORT_ROLE, data_limit=int(1.5 * GB), id=51),
            "senior": admin("senior", SENIOR_ROLE, id=52),
            "root": admin("root", OWNER_ROLE, id=1),
            "shopadmin": admin("shopadmin", SUPPORT_ROLE, id=53),
            "botaccount": admin("botaccount", account_role, id=2),
        }
        self.user = {"id": 7, "username": "u7", "admin": {"username": "helper"}}

    async def get_current_admin(self, **_kwargs: Any) -> dict[str, Any]:
        return dict(self.account)

    async def get_admin(self, username: str) -> dict[str, Any] | None:
        return self.admins.get(username)

    async def get_admins(self) -> list[dict[str, Any]]:
        return list(self.admins.values())

    async def get_admins_simple(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"username": name} for name in self.admins]

    async def get_admin_roles(self) -> list[dict[str, Any]]:
        return [{key: role[key] for key in ("id", "name", "is_owner")}
                for role in (OWNER_ROLE, SUPPORT_ROLE, SENIOR_ROLE, LIMITED_ROLE)]

    async def get_admin_role(self, role_id: int) -> dict[str, Any]:
        return next(r for r in (OWNER_ROLE, SUPPORT_ROLE, SENIOR_ROLE, LIMITED_ROLE) if r["id"] == role_id)

    async def get_admin_roles_with_limits(self) -> list[dict[str, Any]]:
        return [OWNER_ROLE, SUPPORT_ROLE, SENIOR_ROLE, LIMITED_ROLE]

    async def get_user_by_id(self, _user_id: int, **_kwargs: Any) -> dict[str, Any]:
        return dict(self.user)

    async def modify_admin(self, username: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.sent.append((username, payload))
        return {}

    async def reset_admin_usage(self, username: str) -> dict[str, Any]:
        self.sent.append((username, "reset"))
        return {}

    async def set_owner_by_id(self, user_id: int, username: str) -> dict[str, Any]:
        self.sent.append((user_id, username))
        return {}


class AdminEditCase(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_account(OWNER_ROLE)

    def use_account(self, role: dict[str, Any], **account: Any) -> None:
        panel = AdminPanel(role, **account)
        self.use_platform_account(panel, panel.account)

    async def edit(self, username: str = "helper", **fields: str) -> dict[str, list[str]]:
        form = {"role_id": "4", "data_limit_gb": "1.5", "enabled": "1", "password": "", "note": ""}
        return await self.post(f"/pg/admins/{username}/edit", {**form, **fields})

    async def logged(self) -> list[tuple[str, str]]:
        async with self.engine.connect() as conn:
            return [tuple(row) for row in await conn.execute(select(ShopStaffAction.action, ShopStaffAction.reason))]


class AdminEditTests(AdminEditCase):
    @staticmethod
    def name_opens(page: str, name: str) -> str:
        """The attributes of the control that is the admin's name in the list; empty when it is plain text."""
        control = re.search(rf"<(?:button|a) ([^>]*)>{name}</(?:button|a)>", page)
        return control.group(1) if control else ""

    async def test_the_list_offers_editing_except_for_the_owner_and_its_own_account(self) -> None:
        page = (await self.get_page("/pg/admins")).text
        offered = {name for name in self.panel.admins if f"/pg/admins/{name}/edit" in page}
        self.assertEqual(offered, {"helper", "senior", "shopadmin"})
        self.assertEqual({name for name in self.panel.admins if self.name_opens(page, name)}, offered)

    async def test_the_name_of_a_shops_admin_opens_the_representatives_page(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                               .values(pg_admin_username="shopadmin"))
        self.assertIn('href="/resellers/5/edit"', self.name_opens((await self.get_page("/pg/admins")).text, "shopadmin"))

    async def test_saving_the_untouched_form_sends_nothing(self) -> None:
        self.panel.admins["helper"]["data_limit"] = 1610612735
        await self.edit()
        self.assertEqual(self.panel.sent, [])

    async def test_only_the_changed_fields_are_sent(self) -> None:
        await self.edit(data_limit_gb="3", note="night shift")
        self.assertEqual(self.panel.sent, [("helper", {"data_limit": 3 * GB, "note": "night shift"})])
        self.assertEqual(await self.logged(), [("pg_admin_edit", "helper: سقف حجم، یادداشت")])

    async def test_an_unlimited_cap_is_sent_as_zero_because_the_panel_ignores_an_empty_one(self) -> None:
        await self.edit(data_limit_gb="0")
        self.assertEqual(self.panel.sent, [("helper", {"data_limit": 0})])

    async def test_role_status_and_password(self) -> None:
        self.assertIn("err", await self.edit(password="short"))
        self.assertEqual(self.panel.sent, [])
        await self.edit(role_id="5", enabled="", password="Strong-PASS-1234")
        self.assertEqual(self.panel.sent,
                         [("helper", {"role_id": 5, "status": "disabled", "password": "Strong-PASS-1234"})])
        self.assertNotIn("Strong-PASS-1234", str(await self.logged()))

    async def test_the_owner_role_is_never_handed_out(self) -> None:
        self.assertIn("err", await self.edit(role_id="1"))
        self.assertEqual(self.panel.sent, [])

    async def test_the_owner_and_the_panels_own_account_are_locked(self) -> None:
        self.assertEqual((await self.edit("root"))["err"], [OWNER_LOCKED])
        self.assertEqual((await self.edit("botaccount"))["err"], [SELF_LOCKED])
        self.assertEqual(self.panel.sent, [])

    async def test_a_shops_admin_is_not_edited_here(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                               .values(pg_admin_username="shopadmin"))
        for path in ("/pg/admins/shopadmin/edit", "/pg/admins/shopadmin/reset-usage"):
            query = await self.post(path, {"data_limit_gb": "9", "reason": "checked by staff"})
            self.assertEqual(query["err"], [SHOP_LOCKED])
        self.assertEqual(self.panel.sent, [])

    async def test_a_web_staff_login_keeps_its_password_and_follows_the_new_role(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(insert(PgStaffAccess).values(
                pg_username="helper", web_username="helper", web_password_hash="x", is_active=True, pg_role_id=4))
        self.assertIn("err", await self.edit(password="Strong-PASS-1234"))
        self.assertEqual(self.panel.sent, [])
        await self.edit(role_id="5")
        async with self.engine.connect() as conn:
            self.assertEqual(await conn.scalar(select(PgStaffAccess.pg_role_id)), 5)

    async def test_an_admin_whose_subscription_ended_is_not_switched_on(self) -> None:
        self.panel.admins["helper"]["status"] = "disabled"
        async with self.engine.begin() as conn:
            await conn.execute(insert(PgAdminSubscription).values(pg_username="helper", access_status="expired"))
        self.assertIn("err", await self.edit())
        self.assertEqual(self.panel.sent, [])

    async def test_reset_needs_a_reason_and_is_logged(self) -> None:
        self.assertIn("err", await self.post("/pg/admins/helper/reset-usage", {"reason": ""}))
        await self.post("/pg/admins/helper/reset-usage", {"reason": "new month"})
        self.assertEqual(self.panel.sent, [("helper", "reset")])
        self.assertEqual(await self.logged(), [("pg_admin_reset_usage", "new month")])

    async def test_the_form_escapes_the_note_and_offers_no_owner_role(self) -> None:
        self.panel.admins["helper"]["note"] = "<script>alert(1)</script>"
        page = await self.get_page("/pg/admins/helper/edit")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("<script>alert", page.text)
        self.assertIn('<option value="5"', page.text)
        self.assertNotIn('<option value="1"', page.text)


class LimitedAccountTests(AdminEditCase):
    """The panel account is not PasarGuard's owner."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_account(LIMITED_ROLE, data_limit=5 * GB)

    async def manage(self, *names: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(insert(PgStaffAccess), [
                {"pg_username": n, "web_username": n, "web_password_hash": "x", "is_active": True} for n in names])

    async def test_an_admin_it_does_not_manage_is_out_of_reach(self) -> None:
        self.assertEqual((await self.edit(note="x"))["err"], [ADMIN_OUT_OF_SCOPE])
        self.assertEqual(self.panel.sent, [])

    async def test_it_cannot_raise_a_role_or_cap_above_its_own(self) -> None:
        await self.manage("helper")
        for fields in ({"role_id": "5"}, {"data_limit_gb": "6"}, {"data_limit_gb": "0"}):
            with self.subTest(fields=fields):
                self.assertIn("err", await self.edit(**fields))
        self.assertEqual(self.panel.sent, [])

    async def test_it_cannot_touch_an_admin_with_a_higher_role(self) -> None:
        await self.manage("senior")
        self.assertEqual((await self.edit("senior", enabled=""))["err"], [ABOVE_ACCOUNT])
        self.assertEqual(self.panel.sent, [])

    async def test_without_admins_update_nothing_is_changed(self) -> None:
        role = {**LIMITED_ROLE, "permissions": {"admins": {"read": True}, "users": FULL}}
        self.use_account(role)
        await self.manage("helper")
        page = (await self.get_page("/pg/admins")).text
        self.assertIn("helper", page)
        self.assertNotIn("/edit", page.split("<tbody>")[1].split("</tbody>")[0])
        self.assertEqual((await self.edit(note="x"))["err"], [NOT_ALLOWED])
        self.assertEqual((await self.post("/pg/admins/helper/reset-usage", {"reason": "new month"}))["err"], [NOT_ALLOWED])
        self.assertEqual(self.panel.sent, [])


class OtherStaffTests(PgRoleCase):
    """A shop whose own PasarGuard role allows everything still does not manage admins or owners here."""

    async def test_a_shop_reaches_neither_the_admin_form_nor_the_owner_change(self) -> None:
        self.use_role({"admins": FULL, "users": {**FULL, "set_owner": True}})
        platform = AdminPanel(OWNER_ROLE)
        for target in ("app.api.pg_pages.get_pg", "app.api.pg_page_common.get_pg", "app.api.pg_admin_pages.get_pg", "app.services.pasarguard.get_pg"):
            patcher = patch(target, lambda: platform)
            patcher.start()
            self.addCleanup(patcher.stop)
        for path in ("/pg/admins/helper/edit", "/pg/users/1/owner"):
            page = await self.get(path)
            self.assertNotEqual(page.status_code, 200, path)
            self.assertNotIn("senior", page.text)
        self.assertNotIn("/owner", (await self.get("/pg/users")).text)
        for path in ("/pg/admins/helper/edit", "/pg/admins/helper/reset-usage", "/pg/users/1/owner"):
            response = await self.post(path, {"admin_username": "senior", "reason": "move it", "note": "x"})
            self.assertEqual(response.status_code, 303, path)
        self.assertEqual((self.panel.writes, platform.sent, platform.writes), ([], [], []))


class OwnerChangeTests(AdminEditCase):
    async def move(self, target: str = "senior", reason: str = "requested") -> dict[str, list[str]]:
        return await self.post("/pg/users/7/owner", {"admin_username": target, "reason": reason})

    async def test_a_user_moves_to_another_admin_with_a_reason(self) -> None:
        self.assertIn("err", await self.move(reason=""))
        self.assertIn("err", await self.move(target="nobody"))
        self.assertIn("err", await self.move(target="helper"))
        self.assertEqual(self.panel.sent, [])
        self.assertIn("ok", await self.move())
        self.assertEqual(self.panel.sent, [(7, "senior")])
        self.assertEqual(await self.logged(), [("pg_owner_change", "requested")])

    async def test_a_customers_service_is_not_moved(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(insert(UserService).values(bot_user_id=5, pg_user_id=7, pg_username="u7"))
        self.assertEqual((await self.move())["err"], [LINKED_SERVICE])
        self.assertEqual(self.panel.sent, [])

    async def test_users_do_not_move_from_or_to_a_shop(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                               .values(pg_admin_username="shopadmin"))
        self.assertIn("err", await self.move(target="shopadmin"))
        form = await self.get_page("/pg/users/7/owner")
        self.assertNotIn("shopadmin", form.text)
        self.assertIn("senior", form.text)
        self.panel.user["admin"] = {"username": "shopadmin"}
        self.assertEqual((await self.move())["err"], [SHOP_OWNER])
        self.assertEqual(self.panel.sent, [])

    async def test_a_role_without_set_owner_moves_nothing(self) -> None:
        role = {**LIMITED_ROLE, "permissions": {"admins": FULL, "users": FULL}}
        self.use_account(role)
        self.assertIn("err", await self.move())
        self.assertEqual(self.panel.sent, [])
