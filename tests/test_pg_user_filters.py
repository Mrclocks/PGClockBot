"""Filters and search of the PasarGuard user list, and a user's note: the panel filters across every user, and a
shop never widens the list past its own admin."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from app.services.pg_user_edit import edited_note, typed_note
from app.services.pg_user_list import PgUserQuery, parse_pg_user_query
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import SHOP_ADMIN, PgRoleCase
from tests.test_pg_users_web_sort import SortRecordingPanel, _list_query
from tests.test_pg_write_routes_authz import RecordingPanel

OWNER = {"role": "admin", "pg_is_owner": True}


class QueryTests(unittest.TestCase):
    def test_unknown_choices_are_dropped(self) -> None:
        for raw in ({"status": "' or 1"}, {"group": "-1"}, {"group": "99999999999"}, {"group": "۵x"}, {"group": "0"}):
            self.assertEqual(parse_pg_user_query(raw, OWNER), PgUserQuery(), raw)

    def test_links_keep_the_other_choices(self) -> None:
        query = PgUserQuery(q="ali", status="active", group=3, admin="a&b", sort="u")
        self.assertEqual(query.href(2), "/pg/users?q=ali&status=active&group=3&admin=a%26b&sort=u&page=2")
        self.assertEqual(query.href(group=None, admin=""), "/pg/users?q=ali&status=active&sort=u")

    def test_only_the_panel_owner_chooses_an_admin(self) -> None:
        self.assertEqual(parse_pg_user_query({"admin": "x"}, OWNER).admin, "x")
        self.assertEqual(parse_pg_user_query({"admin": "x"}, {"role": "admin", "pg_is_owner": False}).admin, "")

    def test_a_note_is_written_only_when_it_changed(self) -> None:
        user = {"note": "line one\nline two"}
        self.assertEqual(edited_note({"note": "line one\r\nline two "}, user), {})
        self.assertEqual(edited_note({}, user), {})
        self.assertEqual(edited_note({"note": ""}, user), {"note": ""})
        with self.assertRaises(ValueError):
            typed_note({"note": "x" * 501})


class OwnerPanel(RecordingPanel):
    def __init__(self) -> None:
        super().__init__()
        self.user_queries: list[dict[str, Any]] = []
        self.found: list[dict[str, Any]] = [{"id": 7, "username": "u7", "status": "active", "note": "<i>vip</i>"}]

    async def get_users(self, **params: Any) -> dict[str, Any]:
        self.user_queries.append(params)
        rows = self.found if "ids" in params or not params.get("search", "").isdigit() else []
        return {"users": rows, "total": len(rows)}

    async def get_groups_simple(self) -> list[dict[str, Any]]:
        return [{"id": 3, "name": "<b>VIP</b>"}]

    async def get_user_templates_simple(self) -> list[dict[str, Any]]:
        return []

    async def get_admins_simple(self) -> list[dict[str, Any]]:
        self.__dict__["admin_reads"] = self.__dict__.get("admin_reads", 0) + 1
        return [{"username": "helper"}]


class OwnerListTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(OwnerPanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_every_choice_is_applied_by_the_panel(self) -> None:
        page = await self.get_page("/pg/users?status=limited&group=3&admin=helper&q=ali&sort=e")
        self.assertEqual(page.status_code, 200)
        [sent] = self.panel.user_queries
        self.assertEqual({key: sent[key] for key in ("status", "group", "admin", "search", "sort")},
                         {"status": "limited", "group": 3, "admin": "helper", "search": "ali", "sort": "expire"})
        self.assertNotIn("<b>VIP", page.text)
        self.assertNotIn("<i>vip", page.text)

    async def test_a_number_nobody_is_named_after_is_tried_as_an_id(self) -> None:
        page = await self.get_page("/pg/users?q=7")
        self.assertEqual([query.get("ids") for query in self.panel.user_queries], [None, [7]])
        self.assertIn("u7", page.text)

    async def test_admins_are_read_only_for_the_opened_filter(self) -> None:
        await self.get_page("/pg/users")
        self.assertNotIn("admin_reads", self.panel.__dict__)
        form = await self.get_page("/pg/users/filter?admin=helper&group=3&status=active&q=%22%3E")
        self.assertIn('<option value="helper" selected>', form.text)
        self.assertIn('<option value="3" selected>', form.text)
        self.assertIn('name="status" value="active"', form.text)
        self.assertNotIn('value="">"', form.text)


class ShopListTests(PgRoleCase):
    def use_list_panel(self, permissions: dict[str, Any]) -> SortRecordingPanel:
        with patch("tests.test_pg_role_page_access.RolePanel", SortRecordingPanel):
            panel = self.use_role(permissions)
        assert isinstance(panel, SortRecordingPanel)
        return panel

    async def test_a_shop_cannot_ask_for_another_admins_users(self) -> None:
        panel = self.use_list_panel({"users": {"read": True}})
        self.assertEqual((await self.get("/pg/users?admin=rival&status=active")).status_code, 200)
        sent = _list_query(panel)
        self.assertEqual((sent["admin"], sent["status"]), (SHOP_ADMIN, "active"))

    async def test_the_shops_filter_names_no_admin(self) -> None:
        self.use_list_panel({"users": {"read": True}, "groups": {"read_simple": True}})
        form = await self.get("/pg/users/filter?admin=rival")
        self.assertEqual(form.status_code, 200)
        self.assertNotIn('name="admin"', form.text)
        self.assertNotIn("rival", form.text)

    async def test_a_role_without_the_users_page_gets_no_filter(self) -> None:
        self.use_role({"nodes": {"read": True}})
        self.assertNotEqual((await self.get("/pg/users/filter")).status_code, 200)

    async def test_a_note_alone_is_saved_without_touching_volume_or_time(self) -> None:
        panel = self.use_role({"users": {"read": True, "update": True}, "groups": {"read_simple": True}})
        with patch.object(panel, "modify_user_by_id", AsyncMock(return_value={})) as modify:
            await self.post("/pg/users/1/edit", {"note": "called back"})
        modify.assert_awaited_once_with(1, {"status": "active", "note": "called back"})


if __name__ == "__main__":
    unittest.main()
