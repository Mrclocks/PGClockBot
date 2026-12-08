"""v4.2.2 — plans reply labels must not collide with admin users/resellers hub."""

from __future__ import annotations

import unittest


class PlansLabelCollisionTests(unittest.TestCase):
    def test_audience_labels_distinct_from_admin_users_resellers(self):
        # Labels come from settings now; check the buttons the audience step builds.
        from app.bot.keyboards import _t
        from app.bot.reply_keyboards import _admin_plans_audience_entries
        from app.services.users import DEFAULT_SETTINGS

        ui = dict(DEFAULT_SETTINGS)
        labels = [text for _action, text in _admin_plans_audience_entries(ui)]
        self.assertEqual(
            labels, ["📦 پلن‌های کاربران", "🤝 پلن‌های نمایندگان", "🏷 برچسب دسته", "⏱ بسته حجم و زمان"]
        )
        for hub_label in (_t(ui, "btn_adm_users"), _t(ui, "btn_adm_resellers")):
            self.assertNotIn(hub_label, labels)

if __name__ == "__main__":
    unittest.main()
