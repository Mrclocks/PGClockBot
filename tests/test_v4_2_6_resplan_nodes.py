"""v4.2.6 — reseller plan groups/role required + bot PG nodes parity."""

from __future__ import annotations

import unittest
from pathlib import Path
from tests.template_source import template_with_includes

ROOT = Path(__file__).resolve().parents[1]
RESELLER_PAGES = (ROOT / "app/api/reseller_pages.py").read_text(encoding="utf-8")
PLANS_HTML = template_with_includes("plans.html")
EDIT_HTML = (ROOT / "app/web/templates/reseller_plan_edit.html").read_text(encoding="utf-8")


class ResellerPlanRequiredFieldsTests(unittest.TestCase):
    def test_web_create_requires_groups_and_role(self):
        self.assertIn("reseller-groups", PLANS_HTML)
        # Role required for subscription kinds via JS (addons strip required)
        self.assertIn("reseller-pg-role", PLANS_HTML)
        self.assertIn("setAttribute('required'", PLANS_HTML)
        self.assertIn("حداقل یک گروه پاسارگارد الزامی است", RESELLER_PAGES)
        self.assertIn("نقش پاسارگارد الزامی است", RESELLER_PAGES)

    def test_web_edit_requires_groups_and_role(self):
        self.assertIn("edit-groups", EDIT_HTML)
        self.assertIn("edit-pg-role", EDIT_HTML)
        self.assertIn("setAttribute('required'", EDIT_HTML)
        # Edit save validates both for subscription plans
        edit_save = RESELLER_PAGES[
            RESELLER_PAGES.find("async def reseller_plan_edit_save") : RESELLER_PAGES.find(
                "async def reseller_plan_toggle"
            )
        ]
        self.assertIn("حداقل یک گروه پاسارگارد الزامی است", edit_save)
        self.assertIn("نقش پاسارگارد الزامی است", edit_save)
        # Addon branch may clear groups; subscription path must still require them
        self.assertIn("_is_addon_plan_kind", edit_save)

if __name__ == "__main__":
    unittest.main()
