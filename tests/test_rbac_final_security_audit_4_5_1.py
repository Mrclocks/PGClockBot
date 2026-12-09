"""PasarGuard roles grant capabilities by their permission matrix, never by name, and fail closed."""
from __future__ import annotations

import unittest

from app.services.pg_access import (
    map_pg_role_actions,
    map_pg_role_to_features,
    map_pg_role_writes,
    role_user_actions,
    staff_pg_action,
    staff_user_actions,
)


def _dashagh_role(**user_perms) -> dict:
    """Future custom PG role — permissions only, never by name."""
    return {
        "id": 99,
        "name": "dashagh",
        "is_owner": False,
        "permissions": {
            "system": {"read": True},
            "users": {
                "read": True,
                "create": user_perms.get("create", True),
                "update": user_perms.get("update", False),
                "delete": user_perms.get("delete", False),
                "reset_usage": False,
                "revoke_sub": False,
            },
            "hosts": {"read": True, "create": False, "update": False, "delete": False},
            "nodes": {"read": False, "create": False, "update": False, "delete": False, "reconnect": False},
            "templates": {"read": True, "create": False, "update": False, "delete": False},
            "groups": {"read": True, "create": False, "update": False, "delete": False},
        },
    }



class FutureRoleFailClosed(unittest.TestCase):
    def test_dashagh_users_create_only(self):
        role = _dashagh_role(create=True)
        features = map_pg_role_to_features(role)
        self.assertIn("pg_users", features)
        self.assertIn("pg_overview", features)
        self.assertNotIn("pg_nodes", features)  # no node actions at all
        self.assertIn("pg_hosts", features)  # read-only still lists the page
        actions = map_pg_role_actions(role)
        self.assertTrue(actions["users"]["create"])
        self.assertFalse(actions["users"]["update"])
        self.assertFalse(actions["hosts"]["create"])
        self.assertFalse(actions["hosts"]["delete"])
        self.assertFalse(actions["nodes"]["reconnect"])
        ua = role_user_actions(role)
        self.assertTrue(ua["create"])
        self.assertFalse(ua["update"])
        self.assertFalse(ua["delete"])

    def test_empty_permissions_deny_all(self):
        role = {"id": 1, "name": "dashagh", "is_owner": False, "permissions": {}}
        self.assertEqual(map_pg_role_to_features(role), [])
        actions = map_pg_role_actions(role)
        for res, flags in actions.items():
            self.assertTrue(all(v is False for v in flags.values()), msg=res)
        writes = map_pg_role_writes(role)
        self.assertTrue(all(v is False for v in writes.values()))

    def test_unknown_role_name_does_not_grant_access(self):
        """Name alone never unlocks capabilities."""
        role = {"id": 7, "name": "administrator", "is_owner": False, "permissions": {}}
        self.assertEqual(map_pg_role_to_features(role), [])
        self.assertFalse(map_pg_role_actions(role)["users"]["create"])


class RestrictedAdminBoundaries(unittest.TestCase):
    def test_staff_dict_with_limited_actions(self):
        staff = {
            "role": "reseller",
            "bot_user_id": 3,
            "pg_actions": map_pg_role_actions(_dashagh_role()),
            "pg_user_actions": role_user_actions(_dashagh_role()),
            "pg_writes": map_pg_role_writes(_dashagh_role()),
            "pg_permissions": map_pg_role_to_features(_dashagh_role()),
        }
        self.assertTrue(staff_user_actions(staff)["create"])
        self.assertFalse(staff_user_actions(staff)["update"])
        self.assertFalse(staff_pg_action(staff, "hosts", "create"))
        self.assertFalse(staff_pg_action(staff, "hosts", "delete"))
        self.assertFalse(staff_pg_action(staff, "nodes", "create"))
        self.assertFalse(staff_pg_action(staff, "nodes", "reconnect"))

    def test_owner_full_access(self):
        from app.services.pg_access import (
            full_pg_owner_features,
            map_pg_role_actions,
            role_user_actions,
        )

        admin = {
            "role": "admin",
            "pg_permissions": full_pg_owner_features(),
            "pg_actions": map_pg_role_actions({"is_owner": True}),
            "pg_user_actions": role_user_actions({"is_owner": True}),
            "pg_is_owner": True,
        }
        self.assertTrue(staff_pg_action(admin, "hosts", "delete"))
        self.assertTrue(staff_pg_action(admin, "nodes", "reconnect"))
        self.assertTrue(staff_user_actions(admin)["delete"])
        # Hybrid: bare admin session without enrichment is fail-closed for PG
        self.assertFalse(staff_pg_action({"role": "admin"}, "hosts", "delete"))






if __name__ == "__main__":
    unittest.main()
