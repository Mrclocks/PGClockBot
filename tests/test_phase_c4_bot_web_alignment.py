"""Phase C4 — Bot/Web authorization alignment tests."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.services.authz import (
    authz_from_profile,
    authz_from_staff,
    can_shop,
    resolve_shop_permissions_from_profile,
    shop_feature_allowed,
    shop_menu_keys,
)
from app.services.resellers import FEATURE_PERMS, has_bot_perm, has_perm


class CrossPlatformShopParityTests(unittest.TestCase):
    def test_empty_acl_denies_both_surfaces(self):
        profile = SimpleNamespace(is_active=True, web_permissions="", bot_permissions="payments")
        for key, _ in FEATURE_PERMS:
            self.assertFalse(has_perm(profile, key), key)
            self.assertFalse(has_bot_perm(profile, key), key)
            self.assertFalse(shop_feature_allowed(key=key, profile=profile), key)
        # Divergent bot_permissions column must not grant access
        self.assertFalse(has_bot_perm(profile, "payments"))

    def test_none_uses_default_both_surfaces(self):
        profile = SimpleNamespace(is_active=True, web_permissions=None, bot_permissions=None)
        self.assertTrue(has_perm(profile, "dashboard"))
        self.assertTrue(has_bot_perm(profile, "dashboard"))
        self.assertTrue(shop_feature_allowed(key="payments", profile=profile))

    def test_web_staff_session_matches_bot_profile(self):
        profile = SimpleNamespace(
            is_active=True,
            web_permissions="dashboard,orders",
            bot_permissions="payments,stats",  # stale mirror — ignored
        )
        resolved = resolve_shop_permissions_from_profile(profile)
        staff = {"role": "reseller", "permissions": list(resolved or [])}
        for key, _ in FEATURE_PERMS:
            web = can_shop(authz_from_staff(staff), key)
            bot = has_bot_perm(profile, key)
            self.assertEqual(web, bot, key)
            self.assertEqual(web, shop_feature_allowed(key=key, staff=staff), key)

    def test_admin_bypass_web_and_bot(self):
        profile = SimpleNamespace(is_active=True, web_permissions="")
        self.assertTrue(has_perm(profile, "payments", role="admin"))
        self.assertTrue(shop_feature_allowed(key="payments", role="admin"))
        from app.bot.auth import can_shop_feature

        admin = SimpleNamespace(role="admin", telegram_id=1)
        self.assertTrue(can_shop_feature("payments", profile=profile, db_user=admin))

    def test_menu_keys_match_allowed_features(self):
        profile = SimpleNamespace(is_active=True, web_permissions="dashboard,tickets")
        keys = shop_menu_keys(profile=profile)
        self.assertIn("dashboard", keys)
        self.assertIn("tickets", keys)
        # Intentional subsets must stay subsets (no full-shop soft-inject).
        self.assertNotIn("orders", keys)
        self.assertNotIn("plans", keys)
        self.assertNotIn("stats", keys)

    def test_pg_staff_web_has_empty_shop(self):
        staff = {"role": "pg_staff", "permissions": [], "pg_permissions": ["pg_overview"]}
        self.assertFalse(shop_feature_allowed(key="dashboard", staff=staff))
        self.assertEqual(shop_menu_keys(staff=staff), frozenset())


class BotAuthHelperTests(unittest.TestCase):
    def test_can_shop_feature_reseller(self):
        from app.bot.auth import can_shop_feature

        profile = SimpleNamespace(is_active=True, web_permissions="plans")
        user = SimpleNamespace(role="reseller", telegram_id=99)
        self.assertTrue(can_shop_feature("plans", profile=profile, db_user=user))
        self.assertFalse(can_shop_feature("stats", profile=profile, db_user=user))


class AuthzFromProfileTests(unittest.TestCase):
    def test_inactive_denied(self):
        profile = SimpleNamespace(is_active=False, web_permissions="dashboard")
        ctx = authz_from_profile(profile)
        self.assertFalse(can_shop(ctx, "dashboard"))


if __name__ == "__main__":
    unittest.main()
