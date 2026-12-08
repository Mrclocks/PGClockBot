"""PasarGuard role matrix, panel credentials per role, and the RTL form and number contracts."""
from __future__ import annotations

import pathlib
import re
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.pasarguard import PasarGuardError
from app.services.pg_access import staff_pg_action, staff_user_actions
from app.services.plans_catalog import staff_can_create_pg_template


ROOT = pathlib.Path(__file__).resolve().parents[1]
PANEL_JS = (ROOT / "app" / "web" / "static" / "panel.js").read_text(encoding="utf-8")
PANEL_CSS = (ROOT / "app" / "web" / "static" / "panel.css").read_text(encoding="utf-8")


class RoleMatrixAuthz(unittest.TestCase):
    def test_owner_never_gets_admin_row_actions_in_template(self):
        html = (ROOT / "app" / "web" / "templates" / "pg_admins.html").read_text(encoding="utf-8")
        self.assertIn("{% if src != 'owner' %}", html)
        owner_block = html.split("{% elif src == 'owner' %}", 1)[1].split(
            "{% elif src == 'pg_staff' %}", 1
        )[0]
        self.assertNotIn("row_actions", owner_block)
        # Actions column only rendered when not owner
        self.assertIn("{% call row_actions() %}", html.split("{% if src != 'owner' %}", 1)[1][:400])

    def test_admin_bypasses_staff_pg_action(self):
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
            "pg_writes": {"templates": True},
            "pg_is_owner": True,
        }
        self.assertTrue(staff_pg_action(admin, "hosts", "create"))
        self.assertTrue(staff_pg_action(admin, "users", "delete"))
        self.assertTrue(staff_can_create_pg_template(admin))
        self.assertTrue(staff_user_actions(admin)["create"])
        # Hybrid fail-closed without enrichment
        self.assertFalse(staff_pg_action({"role": "admin"}, "hosts", "create"))

    def test_reseller_limited_permissions_denied(self):
        reseller = {
            "role": "reseller",
            "bot_user_id": 9,
            "pg_writes": {"hosts": False, "templates": True, "users": True},
            "pg_actions": {
                "hosts": {"create": False, "update": False, "delete": False},
                "templates": {"create": False, "update": True, "delete": False},
                "users": {"create": True, "update": False, "delete": False},
            },
            "pg_user_actions": {
                "create": True,
                "update": False,
                "delete": False,
                "reset_usage": False,
                "revoke_sub": False,
                "disable": False,
                "enable": False,
            },
        }
        self.assertFalse(staff_pg_action(reseller, "hosts", "create"))
        self.assertFalse(staff_can_create_pg_template(reseller))
        self.assertTrue(staff_pg_action(reseller, "templates", "update"))
        ua = staff_user_actions(reseller)
        self.assertTrue(ua["create"])
        self.assertFalse(ua["update"])
        self.assertFalse(ua["delete"])

    def test_pg_staff_limited_permissions_denied(self):
        staff = {
            "role": "pg_staff",
            "pg_admin_username": "s1",
            "pg_writes": {"groups": True},
            "pg_actions": {
                "groups": {"create": False, "update": True, "delete": False},
                "hosts": {"create": False, "update": False, "delete": False},
            },
            "pg_user_actions": {"create": False, "update": False, "delete": False},
        }
        self.assertFalse(staff_pg_action(staff, "groups", "create"))
        self.assertTrue(staff_pg_action(staff, "groups", "update"))
        self.assertFalse(staff_pg_action(staff, "hosts", "delete"))
        self.assertFalse(staff_user_actions(staff)["create"])


class StaffPgCredentialMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_admin_uses_owner_client(self):
        from app.api.pg_pages import _staff_pg

        fake = MagicMock()
        with patch("app.api.pg_pages.get_pg", return_value=fake):
            client, as_owner = await _staff_pg(
                AsyncMock(),
                {
                    "role": "admin",
                    "web_owner": True,
                    "pg_is_owner": True,
                    "org_principal_id": 1,
                    "org_depth": 0,
                    "org_parent_id": None,
                    "org_status": "active",
                },
            )
        self.assertTrue(as_owner)
        self.assertIs(client, fake)

    async def test_reseller_never_gets_owner_client(self):
        from app.api.pg_pages import _staff_pg

        fake = MagicMock()
        with (
            patch("app.api.pg_pages.get_pg") as gp,
            patch(
                "app.api.pg_pages.get_pg_for_reseller",
                new=AsyncMock(return_value=fake),
            ),
        ):
            client, as_owner = await _staff_pg(
                AsyncMock(),
                {"role": "reseller", "bot_user_id": 7, "pg_admin_username": "r"},
            )
        self.assertFalse(as_owner)
        self.assertIs(client, fake)
        gp.assert_not_called()

    async def test_pg_staff_never_gets_owner_client(self):
        from app.api.pg_pages import _staff_pg

        fake = MagicMock()
        with (
            patch("app.api.pg_pages.get_pg") as gp,
            patch(
                "app.services.pasarguard.get_pg_for_staff",
                new=AsyncMock(return_value=fake),
            ),
        ):
            client, as_owner = await _staff_pg(
                AsyncMock(),
                {"role": "pg_staff", "pg_admin_username": "s1", "pg_staff_id": 2},
            )
        self.assertFalse(as_owner)
        self.assertIs(client, fake)
        gp.assert_not_called()

    async def test_pg_staff_fail_closed_without_credentials(self):
        from app.api.pg_pages import _staff_pg

        with (
            patch("app.api.pg_pages.get_pg") as gp,
            patch(
                "app.services.pasarguard.get_pg_for_staff",
                new=AsyncMock(side_effect=PasarGuardError("رمز ذخیره نشده")),
            ),
        ):
            with self.assertRaises(PasarGuardError):
                await _staff_pg(
                    AsyncMock(),
                    {"role": "pg_staff", "pg_admin_username": "s1"},
                )
        gp.assert_not_called()


class RtlPayloadSafety(unittest.TestCase):
    def test_panel_js_digit_normalize_targets_number_inputs_only(self):
        self.assertIn('input[type="number"]', PANEL_JS)
        self.assertIn("normalizeNumberText", PANEL_JS)
        m = re.search(r"function unlockNumberInputs\([\s\S]*?\n      \}", PANEL_JS)
        self.assertIsNotNone(m)
        block = m.group(0)
        self.assertIn('input[type="number"]', block)
        self.assertNotIn('input[type="hidden"]', block)
        self.assertIn("function isNumericField", PANEL_JS)
        self.assertIn("function applyNormalize", PANEL_JS)

    def test_table_search_contract_unchanged(self):
        """Users search remains a GET form field — RTL must not rename params."""
        users = (ROOT / "app" / "web" / "templates" / "pg_users.html").read_text(encoding="utf-8")
        self.assertIn('name="q"', users)
        self.assertIn('method="get"', users.lower())
        self.assertIn('action="/pg/users"', users)
        self.assertIn('input[dir="ltr"]::placeholder', PANEL_CSS)
        unlock = PANEL_JS[
            PANEL_JS.find("function unlockNumberInputs") : PANEL_JS.find("function applyNormalize")
        ]
        self.assertIn('input[type="number"]', unlock)
        self.assertNotIn('name="q"', unlock)

    def test_hosts_edit_form_preserves_post_action_contract(self):
        html = (ROOT / "app" / "web" / "templates" / "pg_hosts.html").read_text(encoding="utf-8")
        self.assertIn('action="/pg/hosts/0/edit"', html)
        self.assertIn("form.action = '/pg/hosts/' + hid + '/edit'", html)
        self.assertIn('name="remark"', html)
        self.assertIn('name="address"', html)
        self.assertIn('name="inbound_tag"', html)

    def test_templates_edit_form_preserves_post_action_contract(self):
        html = (ROOT / "app" / "web" / "templates" / "pg_templates.html").read_text(encoding="utf-8")
        self.assertIn('action="/pg/templates/0/edit"', html)
        self.assertIn("form.action = '/pg/templates/' + tid + '/edit'", html)
        self.assertIn('name="name"', html)
        self.assertIn('name="data_limit_gb"', html)
        self.assertIn('name="expire_days"', html)

    def test_groups_edit_form_preserves_post_action_contract(self):
        html = (ROOT / "app" / "web" / "templates" / "pg_groups.html").read_text(encoding="utf-8")
        self.assertIn('action="/pg/groups/0/edit"', html)
        self.assertIn("form.action = '/pg/groups/' + gid + '/edit'", html)
        self.assertIn('name="name"', html)

    def test_number_parser_accepts_persian_digits_same_int(self):
        from app.services.numbers import normalize_digits, parse_int

        self.assertEqual(normalize_digits("۱۲۳"), "123")
        self.assertEqual(parse_int("۱۲۳"), 123)
        self.assertEqual(parse_int("123"), 123)

    def test_user_create_payload_builder_unchanged_by_rtl(self):
        from app.services.pasarguard import build_user_create_payload

        payload = build_user_create_payload(
            username="alice_1",
            group_ids=[1, 2],
            data_limit=1024,
            expire_ts=1700000000,
            hwid_limit=3,
            note="web panel",
        )
        self.assertEqual(payload["username"], "alice_1")
        self.assertEqual(payload["group_ids"], [1, 2])
        self.assertEqual(payload["data_limit"], 1024)
        self.assertIn("expire", payload)
        self.assertEqual(payload["hwid_limit"], 3)
        self.assertEqual(payload["note"], "web panel")


class NoUiOnlyAuthzTemplates(unittest.TestCase):
    def test_mutation_forms_gated_by_server_flags(self):
        hosts = (ROOT / "app" / "web" / "templates" / "pg_hosts.html").read_text(encoding="utf-8")
        self.assertIn("can_create", hosts)
        self.assertIn("can_update", hosts)
        self.assertIn("can_delete", hosts)
        tpls = (ROOT / "app" / "web" / "templates" / "pg_templates.html").read_text(encoding="utf-8")
        self.assertIn("can_create", tpls)
        self.assertIn("can_update", tpls)
        groups = (ROOT / "app" / "web" / "templates" / "pg_groups.html").read_text(encoding="utf-8")
        self.assertIn("can_create", groups)
        self.assertIn("can_update", groups)


if __name__ == "__main__":
    unittest.main()
