"""A shop's reply menu offers only the sections its permissions allow; any granted section brings the dashboard."""

from __future__ import annotations

import unittest

from app.bot.keyboards import reseller_reply_keyboard
from app.db.models import ResellerProfile
from app.services.users import DEFAULT_SETTINGS

SECTION_LABELS = {
    "dashboard": "btn_res_dash", "orders": "btn_res_orders", "payments": "btn_res_payments",
    "tickets": "btn_res_tickets", "plans": "btn_res_plans", "broadcast": "btn_res_broadcast",
    "shop_settings": "btn_res_settings",
}


def offered_sections(permissions: str) -> set[str]:
    profile = ResellerProfile(user_id=5, is_active=True, web_permissions=permissions, billing_mode="fixed")
    texts = {button.text for row in reseller_reply_keyboard(profile).keyboard for button in row}
    return {section for section, label in SECTION_LABELS.items() if DEFAULT_SETTINGS[label] in texts}


class ShopReplyMenuTests(unittest.TestCase):
    def test_each_section_appears_only_with_its_permission(self) -> None:
        for section in SECTION_LABELS:
            with self.subTest(section=section):
                self.assertEqual(offered_sections(f'["{section}"]'), {section, "dashboard"})

    def test_an_explicitly_empty_permission_list_offers_no_section(self) -> None:
        self.assertEqual(offered_sections(""), set())

    def test_no_profile_offers_no_section(self) -> None:
        texts = {button.text for row in reseller_reply_keyboard(None).keyboard for button in row}
        self.assertFalse(texts & {DEFAULT_SETTINGS[label] for label in SECTION_LABELS.values()})
