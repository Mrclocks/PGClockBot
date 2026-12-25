"""A failed panel action never puts library, database or address text on a staff page."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

RAW = "[SQL: SELECT secret] connect to 10.0.0.7:5432 failed"
ACTIONS = ("/pg/templates/3/delete", "/pg/groups/3/delete", "/pg/hosts/3/toggle", "/pg/hosts/3/delete")


class SafeErrorTests(RoutesHarness):
    async def failed(self, path: str, error: Exception) -> str:
        fail = AsyncMock(side_effect=error)
        panel = SimpleNamespace(delete_user_template=fail, delete_group=fail)
        with (
            # Which pages this role opens is not under test here.
            patch("app.services.authz.can_pg_page", return_value=True),
            patch("app.services.plans_catalog.template_allowed_for_staff", return_value=True),
            patch("app.services.plans_catalog.groups_allowed_for_staff", return_value=True),
            patch("app.api.pg_catalog_pages.staff_pg_action", return_value=True),
            patch("app.api.pg_catalog_pages.assert_can_mutate_owned_users", AsyncMock()),
            patch("app.api.pg_catalog_pages._staff_pg", AsyncMock(return_value=(panel, True))),
            patch("app.services.pg_object_scope.assert_owned_host", fail),
        ):
            response = await self.call(OWNER_SESSION, "POST", path)
        self.assertEqual(response.status_code, 303, path)
        location = unquote(response.headers["location"])
        self.assertIn("err=", location, path)
        return location

    async def test_raw_error_text_stays_in_the_log(self) -> None:
        for path in ACTIONS:
            with self.subTest(path):
                shown = await self.failed(path, RuntimeError(RAW))
                self.assertNotIn("10.0.0.7", shown)
                self.assertNotIn("SQL", shown)

    async def test_our_own_words_still_reach_staff(self) -> None:
        for path in ACTIONS:
            with self.subTest(path):
                self.assertIn("این مورد در حال استفاده است", await self.failed(path, ValueError("این مورد در حال استفاده است")))
