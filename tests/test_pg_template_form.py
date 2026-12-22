"""Creating and editing a PasarGuard user template: what is sent, and what a role may store."""

from __future__ import annotations

from typing import Any
from unittest import TestCase

from app.services.pg_template_form import template_create_payload, template_edit_payload
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import ALLOWED_GROUP, OTHER_GROUP, ListingPanel, PgRoleCase
from tests.test_pg_write_routes_authz import RecordingPanel

GB = 1024**3
DAY = 86400
TEMPLATE = {
    "id": 1, "name": "ماهانه", "data_limit": 30 * GB + 1, "expire_duration": 30 * DAY + 60, "hwid_limit": 2,
    "username_prefix": "vip-", "username_suffix": None, "group_ids": [ALLOWED_GROUP, 9], "status": "on_hold",
    "on_hold_timeout": DAY // 2, "reset_usages": True, "data_limit_reset_strategy": "month", "is_disabled": False,
}
# The edit form exactly as it opens for TEMPLATE.
UNCHANGED = {
    "name": "ماهانه", "has_enabled": "1", "is_enabled": "1", "data_limit_gb": "30", "expire_days": "30",
    "data_limit_reset_strategy": "month", "start_policy": "first_connect", "first_connect_wait_days": "0.5",
    "hwid_policy": "limit", "hwid_limit": "2", "username_prefix": "vip-", "username_suffix": "",
    f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP),
}
NEW = {**UNCHANGED, "first_connect_wait_days": "7"}


def edited(**changes: str) -> dict[str, Any]:
    return template_edit_payload(TEMPLATE, {**UNCHANGED, **changes}, {ALLOWED_GROUP, OTHER_GROUP})


class TemplatePayloadTests(TestCase):
    def test_saving_without_a_change_sends_nothing(self) -> None:
        self.assertEqual(edited(), {})

    def test_clearing_a_value_is_sent_in_the_form_pasarguard_accepts(self) -> None:
        payload = edited(data_limit_gb="0", expire_days="0", start_policy="purchase", hwid_policy="panel",
                         username_prefix="", data_limit_reset_strategy="no_reset")
        self.assertEqual(payload, {"data_limit": 0, "expire_duration": 0, "status": "active", "hwid_limit": None,
                                   "username_prefix": "", "data_limit_reset_strategy": "no_reset"})

    def test_unlimited_devices_and_no_wait_cap_are_zero(self) -> None:
        self.assertEqual(edited(hwid_policy="unlimited", first_connect_wait_days=""),
                         {"hwid_limit": 0, "on_hold_timeout": 0})

    def test_switching_to_first_connection_sends_the_period_too(self) -> None:
        template = {**TEMPLATE, "status": "active", "on_hold_timeout": None}
        form = {**UNCHANGED, "first_connect_wait_days": ""}
        self.assertEqual(template_edit_payload(template, form, {ALLOWED_GROUP}),
                         {"status": "on_hold", "expire_duration": 30 * DAY + 60, "on_hold_timeout": 0})

    def test_first_connection_needs_a_period(self) -> None:
        with self.assertRaises(ValueError):
            edited(expire_days="0")
        with self.assertRaises(ValueError):
            template_create_payload({**NEW, "expire_days": "0"})

    def test_a_group_the_form_did_not_offer_stays(self) -> None:
        self.assertEqual(edited(**{f"g_{OTHER_GROUP}": str(OTHER_GROUP)}),
                         {"group_ids": sorted([ALLOWED_GROUP, OTHER_GROUP, 9])})

    def test_a_template_with_only_groups_the_form_did_not_offer_can_be_edited(self) -> None:
        template = {**TEMPLATE, "group_ids": [9]}
        form = {key: value for key, value in UNCHANGED.items() if not key.startswith("g_")}
        self.assertEqual(template_edit_payload(template, {**form, "name": "سالانه"}, {ALLOWED_GROUP}),
                         {"name": "سالانه"})

    def test_a_form_without_the_new_fields_leaves_them_alone(self) -> None:
        form = {"name": "سالانه", "data_limit_gb": "30", "expire_days": "30", f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP)}
        self.assertEqual(template_edit_payload(TEMPLATE, form, {ALLOWED_GROUP}), {"name": "سالانه"})

    def test_a_new_template_carries_every_choice(self) -> None:
        self.assertEqual(template_create_payload({**NEW, "is_enabled": "", "data_limit_gb": "۱٫۵"}), {
            "name": "ماهانه", "group_ids": [ALLOWED_GROUP], "data_limit": GB * 3 // 2, "expire_duration": 30 * DAY,
            "hwid_limit": 2, "username_prefix": "vip-", "data_limit_reset_strategy": "month", "status": "on_hold",
            "on_hold_timeout": 7 * DAY, "is_disabled": True,
        })

    def test_invalid_values_are_refused(self) -> None:
        for bad in ({"name": ""}, {"name": "x" * 65}, {"data_limit_gb": "-1"}, {"data_limit_gb": "nan"},
                    {"expire_days": "99999999"}, {"expire_days": "x"}, {"username_prefix": "a b"},
                    {"username_suffix": "--x"}, {"username_prefix": "x" * 21}, {"hwid_policy": "limit", "hwid_limit": "0"},
                    {"data_limit_reset_strategy": "hourly"}, {"first_connect_wait_days": "-3"},
                    {f"g_{ALLOWED_GROUP}": ""}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edited(**bad)


class TemplateCalls:
    async def get_user_template(self, template_id: int) -> dict[str, Any]:
        return {**TEMPLATE, "id": template_id, "name": "<b>ماهانه</b>"}

    async def create_user_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.__dict__.setdefault("sent", []).append(payload)
        return {"id": 5}

    async def modify_user_template(self, _template_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self.__dict__.setdefault("sent", []).append(payload)
        return {}

    def sent_bodies(self) -> list[dict[str, Any]]:
        return self.__dict__.get("sent", [])


class OwnerTemplatePanel(TemplateCalls, RecordingPanel):
    async def get_groups_simple(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": ALLOWED_GROUP, "name": "g2"}, {"id": 9, "name": "g9"}]


class RoleTemplatePanel(TemplateCalls, ListingPanel):
    pass


class OwnerTemplateFormTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(OwnerTemplatePanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_the_edit_form_opens_with_the_live_values_escaped(self) -> None:
        page = await self.get_page("/pg/templates/1/edit")
        self.assertEqual(page.status_code, 200)
        self.assertIn('value="&lt;b&gt;ماهانه&lt;/b&gt;"', page.text)
        self.assertIn('value="vip-"', page.text)

    async def test_create_and_edit_reach_the_panel(self) -> None:
        self.assertIn("ok", await self.post("/pg/templates", NEW))
        self.assertIn("ok", await self.post("/pg/templates/1/edit", {**UNCHANGED, "g_9": "9", "hwid_limit": "3",
                                                                     "name": "<b>ماهانه</b>"}))
        created, changed = self.panel.sent_bodies()
        self.assertEqual(created["on_hold_timeout"], 7 * DAY)
        self.assertEqual(changed, {"hwid_limit": 3})

    async def test_a_group_the_panel_does_not_list_is_refused(self) -> None:
        self.assertIn("err", await self.post("/pg/templates", {**NEW, "g_77": "77"}))
        self.assertEqual(self.panel.sent_bodies(), [])


class RoleTemplateFormTests(PgRoleCase):
    ACCESS = {"allowed_template_ids": [1], "allowed_group_ids": [ALLOWED_GROUP]}
    PLAIN = {"name": "t", "data_limit_gb": "10", "expire_days": "30", "hwid_policy": "limit", "hwid_limit": "2",
             f"g_{ALLOWED_GROUP}": str(ALLOWED_GROUP)}

    def use_templates(self, limits: dict[str, Any] | None = None, **actions: bool) -> None:
        self.use_role({"templates": {"read": True, **actions}}, self.ACCESS)
        self.panel.__class__ = RoleTemplatePanel
        self.panel.role["limits"] = limits or {}

    async def test_without_the_action_neither_form_nor_save_is_open(self) -> None:
        self.use_templates()
        for path in ("/pg/templates/new", "/pg/templates/1/edit"):
            self.assertEqual((await self.get(path)).status_code, 403, path)
        await self.post("/pg/templates", self.PLAIN)
        await self.post("/pg/templates/1/edit", self.PLAIN)
        self.assertEqual(self.panel.sent_bodies(), [])

    async def test_a_template_outside_the_allow_list_is_closed(self) -> None:
        self.use_templates(create=True, update=True)
        self.assertEqual((await self.get("/pg/templates/2/edit")).status_code, 403)
        await self.post("/pg/templates/2/edit", self.PLAIN)
        self.assertEqual(self.panel.sent_bodies(), [])

    async def test_only_allowed_groups_are_offered_and_taken(self) -> None:
        self.use_templates(create=True)
        page = (await self.get("/pg/templates/new")).text
        self.assertIn(f'name="g_{ALLOWED_GROUP}"', page)
        self.assertNotIn(f'name="g_{OTHER_GROUP}"', page)
        await self.post("/pg/templates", {**self.PLAIN, f"g_{OTHER_GROUP}": str(OTHER_GROUP)})
        self.assertEqual(self.panel.sent_bodies(), [])

    async def test_a_template_beyond_the_role_limits_is_not_stored(self) -> None:
        limits = {"data_limit_max": 20 * GB, "expire_max": 60 * DAY, "max_hwid_per_user": 3,
                  "on_hold_timeout_max": 7 * DAY}
        for beyond in ({"data_limit_gb": "21"}, {"data_limit_gb": "0"}, {"expire_days": "61"}, {"expire_days": "0"},
                       {"hwid_limit": "4"}, {"hwid_policy": "unlimited"},
                       {"start_policy": "first_connect", "first_connect_wait_days": "8"},
                       {"start_policy": "first_connect", "first_connect_wait_days": ""},
                       {"data_limit_reset_strategy": "month"}):
            with self.subTest(beyond=beyond):
                self.use_templates(limits, create=True, update=True)
                response = await self.post("/pg/templates", {**self.PLAIN, **beyond})
                self.assertIn("err=", response.headers["location"])
                self.assertEqual(self.panel.sent_bodies(), [])
        self.assertIn("ok=", (await self.post("/pg/templates", self.PLAIN)).headers["location"])
