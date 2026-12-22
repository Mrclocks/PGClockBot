"""The web panel's PasarGuard user list is sorted by the panel across every user, keeping the shop's scope."""
from __future__ import annotations

import html
import re
import unittest
from typing import Any
from unittest.mock import patch

from app.services.pg_user_list import PgUserQuery, parse_pg_user_query
from tests.test_pg_role_page_access import SHOP_ADMIN, SHOP_USER, PgRoleCase, RolePanel

READ_USERS = {"users": {"read": True}}
MANY = 120


class SortRecordingPanel(RolePanel):
    def __init__(self, permissions: dict[str, Any], access: dict[str, Any] | None = None) -> None:
        super().__init__(permissions, access)
        self.user_queries: list[dict[str, Any]] = []

    async def get_users(self, *_args: Any, **kwargs: Any) -> dict[str, Any]:
        self.user_queries.append(kwargs)
        return {"users": [SHOP_USER], "total": MANY}


def _list_query(panel: SortRecordingPanel) -> dict[str, Any]:
    """The page's own list read; the shop's ownership lookup reads users too, through the cache."""
    return next(query for query in panel.user_queries if "cache_max_age" not in query)


def _header(page: str, label: str) -> str:
    match = re.search(rf"<th[^>]*>{label}</th>", page)
    assert match, label
    return html.unescape(match.group(0))


class HrefTests(unittest.TestCase):
    def test_the_default_order_and_first_page_stay_out_of_the_link(self) -> None:
        self.assertEqual(PgUserQuery().href(), "/pg/users")
        self.assertEqual(PgUserQuery(q="ali & co", sort="e").href(3), "/pg/users?q=ali+%26+co&sort=e&page=3")

    def test_a_tampered_order_links_to_the_default(self) -> None:
        self.assertEqual(parse_pg_user_query({"sort": "x';drop"}, {}).href(2), "/pg/users?page=2")

    def test_a_sorted_column_links_back_to_the_newest_first(self) -> None:
        self.assertEqual(PgUserQuery().sort_href("e"), "/pg/users?sort=e")
        self.assertEqual(PgUserQuery(q="bob", sort="e").sort_href("e"), "/pg/users?q=bob")


class PageTests(PgRoleCase):
    def use_sort_panel(self) -> SortRecordingPanel:
        with patch("tests.test_pg_role_page_access.RolePanel", SortRecordingPanel):
            panel = self.use_role(READ_USERS)
        assert isinstance(panel, SortRecordingPanel)
        return panel

    async def test_the_panel_sorts_the_shop_users_and_the_pager_keeps_the_order(self) -> None:
        panel = self.use_sort_panel()
        response = await self.get("/pg/users?sort=e&q=user")
        self.assertEqual(response.status_code, 200)
        query = _list_query(panel)
        self.assertEqual((query["sort"], query["status"]), ("expire", "active"))
        self.assertEqual(query["admin"], SHOP_ADMIN)
        self.assertIn('aria-sort="ascending"', _header(response.text, "انقضا"))
        self.assertIn('data-sort-href="/pg/users?q=user"', _header(response.text, "انقضا"))
        self.assertIn('data-sort-href="/pg/users?q=user&sort=a"', _header(response.text, "نام کاربری"))
        self.assertIn('href="/pg/users?q=user&amp;sort=e&amp;page=2"', response.text)

    async def test_an_unknown_order_lists_the_newest_first(self) -> None:
        panel = self.use_sort_panel()
        response = await self.get("/pg/users?sort=zz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(_list_query(panel)["sort"], "-created_at")
        self.assertNotIn("status", _list_query(panel))
        self.assertNotIn("aria-sort", _header(response.text, "انقضا"))


if __name__ == "__main__":
    unittest.main()
