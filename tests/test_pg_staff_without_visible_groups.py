"""Staff with panel-assigned groups but an empty selectable list can still create and edit."""

from __future__ import annotations

import unittest

from app.services.pasarguard import build_user_create_payload, build_user_modify_payload
from app.services.plans_catalog import groups_allowed_for_staff


class StaffWithoutVisibleGroupsTests(unittest.TestCase):
    def test_create_and_edit_payloads_preserve_panel_groups(self):
        create = build_user_create_payload(username="n1", group_ids=None)
        self.assertNotIn("group_ids", create)

        modify = build_user_modify_payload(
            username="n1",
            data_limit=1024,
            group_ids=None,
            status="active",
        )
        self.assertNotIn("group_ids", modify)
        self.assertEqual(modify["data_limit"], 1024)

    def test_chosen_group_outside_allow_list_still_denied(self):
        staff = {
            "role": "reseller",
            "pg_access": {"allowed_group_ids": [2], "allowed_template_ids": [1]},
        }
        self.assertFalse(groups_allowed_for_staff(staff, [9]))
        self.assertTrue(groups_allowed_for_staff(staff, [2]))


if __name__ == "__main__":
    unittest.main()
