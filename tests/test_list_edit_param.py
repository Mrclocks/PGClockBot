"""The ``?edit=`` id on the users and shops lists opens only a record id, never another panel path.

The page builds the edit form's fetch path from it (``/users/<id>/edit``) and shows the answer in a
modal, so ``?edit=../logout`` used to make the browser fetch another panel page with the admin's
session.
"""

from __future__ import annotations

import pytest

from app.services.list_query import parse_record_id
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("12", 12), (" 7 ", 7), ("../logout", None), ("12/../../logout", None), ("۱۲", None), ("-1", None), ("", None),
     (None, None)],
)
def test_only_plain_digits_are_a_record_id(raw, expected):
    assert parse_record_id(raw) == expected


class ListEditParamTests(RoutesHarness):
    async def _page(self, path: str) -> str:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_a_path_in_the_edit_id_never_reaches_the_page(self) -> None:
        # The shops list reads the id with the same parse_record_id.
        self.assertNotIn("../logout", await self._page("/users?edit=../logout"))

    async def test_a_record_id_still_opens_its_edit_form(self) -> None:
        self.assertIn('data-modal-load="/users/12/edit?fragment=1"', await self._page("/users?edit=12"))
