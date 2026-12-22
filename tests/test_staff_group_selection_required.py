"""Visible PG groups make selection mandatory; empty visible list keeps it optional."""

from __future__ import annotations

import unittest

from app.services.plans_catalog import (
    resolve_user_write_group_ids,
    staff_must_select_groups,
)


class StaffGroupSelectionRequiredTests(unittest.TestCase):
    def test_empty_visible_list_is_optional(self):
        self.assertFalse(staff_must_select_groups([]))
        self.assertFalse(staff_must_select_groups(None))
        self.assertIsNone(resolve_user_write_group_ids([], visible_groups=[]))
        self.assertIsNone(resolve_user_write_group_ids(None, visible_groups=[]))

    def test_nonempty_visible_list_requires_selection(self):
        visible = [{"id": 1, "name": "g1"}]
        self.assertTrue(staff_must_select_groups(visible))
        with self.assertRaises(ValueError) as ctx:
            resolve_user_write_group_ids([], visible_groups=visible)
        self.assertIn("حداقل یک گروه", str(ctx.exception))
        self.assertEqual(
            resolve_user_write_group_ids([1, 2], visible_groups=visible),
            [1, 2],
        )


if __name__ == "__main__":
    unittest.main()
