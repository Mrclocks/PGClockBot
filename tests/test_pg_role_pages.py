"""«نقش‌ها»: only the PasarGuard owner reaches it, and an edit changes nothing but what was edited."""

from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, select

from app.db.models import ResellerPlan, ShopStaffAction
from app.services.pasarguard import PasarGuardError
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.pg_role_panel import GB, SHOP_ROLE, RoleAdminPanel
from tests.test_pg_role_page_access import PgRoleCase

ROLES = "/pg/roles"
EDIT = f"{ROLES}/5/edit"
LIMITED_ROLE = {"id": 9, "name": "support", "is_owner": False, "permissions": {
    "admins": {"read": True, "update": True}, "admin_roles": {"read": True, "create": True, "update": True, "delete": True}}}


class FormFields(HTMLParser):
    """The values a browser would post from the form as it was rendered."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.values: dict[str, str] = {}
        self._select = ""
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        field = dict(attrs)
        if tag == "input" and field.get("name") and (field.get("type") != "checkbox" or "checked" in field):
            self.values[field["name"]] = field.get("value") or ""
        elif tag == "select":
            self._select = field.get("name") or ""
        elif tag == "option" and "selected" in field:
            self.values[self._select] = field.get("value") or ""


class RolePageCase(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_account(OWNER_ROLE)

    def use_account(self, role: dict[str, Any], live_role: dict[str, Any] | None = None) -> None:
        self.use_platform_account(RoleAdminPanel(live_role or role), {"id": 1, "username": "root", "role": role})

    async def shown(self, path: str = EDIT) -> dict[str, str]:
        page = await self.get_page(path)
        self.assertEqual(page.status_code, 200, page.text[:300])
        return FormFields(page.text).values

    async def save(self, **changes: str | None) -> dict[str, Any]:
        """Edit the shop role from its own form and return what the panel was sent."""
        form = {**await self.shown(), **changes}
        answer = await self.post(EDIT, {key: value for key, value in form.items() if value is not None})
        self.assertNotIn("err", answer)
        return self.panel.writes[-1][2]


class RoleEditTests(RolePageCase):
    async def test_saving_an_unchanged_form_sends_nothing(self) -> None:
        self.assertNotIn("err", await self.post(EDIT, await self.shown()))
        self.assertEqual(self.panel.writes, [])

    async def test_only_the_changed_grants_change(self) -> None:
        sent = await self.save(**{"grant_users.read": "2", "grant_users.update": "0", "grant_nodes.stats": "1",
                                  "grant_groups.read_simple": None})
        before = SHOP_ROLE["permissions"]
        self.assertEqual(sent, {"permissions": {
            **before, "nodes": {"stats": True}, "groups": {"update": {"scope": 2}},
            "users": {"create": True, "read": {"scope": 2}, "delete": {"scope": 0}},
        }})

    async def test_only_the_changed_limits_change(self) -> None:
        sent = await self.save(max_users="", expire_max="30.5", max_hwid_per_user="۳")
        self.assertEqual(sent, {"limits": {
            **SHOP_ROLE["limits"], "max_users": None, "expire_max": 30 * 86_400 + 43_200, "max_hwid_per_user": 3}})

    async def test_allowed_groups_keep_one_the_panel_no_longer_lists(self) -> None:
        self.assertEqual((await self.save(groups_1="1"))["access"]["allowed_group_ids"], [1, 2, 99])
        self.assertEqual((await self.save(groups_1=None, groups_2=None))["access"]["allowed_group_ids"], [99])
        self.assertIsNone((await self.save(groups_choice="all"))["access"]["allowed_group_ids"])
        self.assertEqual((await self.save(templates_choice="only"))["access"]["allowed_template_ids"], [])

    async def test_name_and_switches(self) -> None:
        sent = await self.save(name="تازه", disabled_when_limited="1", can_use_next_plan="1", require_template="1")
        self.assertEqual(sent, {
            "name": "تازه", "disabled_when_limited": True,
            "features": {"can_use_reset_strategy": True, "can_use_next_plan": True},
            "access": {**SHOP_ROLE["access"], "require_template": True}})

    async def test_values_out_of_range_are_refused(self) -> None:
        form = await self.shown()
        bad = [{"name": ""}, {"name": "x" * 65}, {"max_users": "-1"}, {"max_users": "1.5"}, {"max_users": "99999999999"},
               {"data_limit_max": "nan"}, {"data_limit_max": "1e30"}, {"expire_max": "inf"}, {"expire_min": "91"},
               {"grant_users.read": "3"}, {"grant_users.create": "2"}, {"groups_choice": "x"}]
        for change in bad:
            with self.subTest(change=change):
                self.assertIn("err", await self.post(EDIT, {**form, **change}))
        self.assertEqual(self.panel.writes, [])

    async def test_a_form_opened_before_another_change_is_refused(self) -> None:
        form = await self.shown()
        self.panel.roles[5] = {**SHOP_ROLE, "permissions": {}}
        self.assertIn("err", await self.post(EDIT, {**form, "name": "x"}))
        self.assertIn("err", await self.post(EDIT, {**form, "name": "x", "stamp": ""}))
        self.assertEqual(self.panel.writes, [])

    async def test_a_change_reaches_signed_in_admins_even_when_its_answer_is_lost(self) -> None:
        form = {**await self.shown(), "name": "x"}
        self.panel.modify_admin_role = AsyncMock(side_effect=PasarGuardError("secret trace", 502))
        with patch("app.services.pg_role_admin.clear_platform_pg_capability_cache") as cleared:
            self.assertIn("err", await self.post(EDIT, form))
        cleared.assert_called_once()

    async def test_the_owner_role_is_never_changed(self) -> None:
        self.assertEqual((await self.get_page(f"{ROLES}/1/edit")).status_code, 403)
        self.assertIn("err", await self.post(f"{ROLES}/1/edit", {**await self.shown(), "name": "x"}))
        self.assertIn("err", await self.post(f"{ROLES}/1/delete", {"reason": "cleanup"}))
        self.assertEqual(self.panel.writes, [])

    async def test_hostile_names_are_escaped(self) -> None:
        self.panel.roles[5] = {**SHOP_ROLE, "name": '"><script>x</script>'}
        for path in (ROLES, EDIT):
            self.assertNotIn("<script>x", (await self.get_page(path)).text)
        self.assertNotIn("<b>دو", (await self.get_page(EDIT)).text)

    async def test_an_outage_is_not_shown_as_an_empty_list(self) -> None:
        with patch.object(self.panel, "get_admin_roles_with_limits", AsyncMock(side_effect=PasarGuardError("down", status_code=503))):
            page = (await self.get_page("/pg/roles")).text
        self.assertIn("تلاش دوباره", page)
        self.assertNotIn("هنوز نقشی نیست", page)


class RoleCreateAndDeleteTests(RolePageCase):
    async def logged(self) -> list[tuple[Any, ...]]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(select(ShopStaffAction.action, ShopStaffAction.target_id, ShopStaffAction.reason))
            return [tuple(row) for row in rows]

    async def test_a_new_role_allows_nothing_that_was_not_chosen(self) -> None:
        form = await self.shown(f"{ROLES}/new")
        self.assertEqual({value for key, value in form.items() if key.startswith("grant_")}, {"0"})
        self.assertNotIn("err", await self.post(ROLES, {**form, "name": "تازه", "grant_users.read": "1", "data_limit_max": "2"}))
        _kind, sent = self.panel.writes[0]
        self.assertEqual(sent["permissions"], {"users": {"read": {"scope": 1}}})
        self.assertEqual({k: v for k, v in sent["limits"].items() if v is not None}, {"data_limit_max": 2 * GB})
        self.assertEqual(await self.logged(), [("pg_role_create", 9, "تازه")])

    async def test_a_taken_name_is_explained(self) -> None:
        answer = await self.post(ROLES, {**await self.shown(f"{ROLES}/new"), "name": "operator"})
        self.assertEqual(answer["err"], ["نقشی با این نام وجود دارد"])

    async def test_delete_needs_a_reason_and_an_unused_role(self) -> None:
        self.panel.used.add(5)
        for role_id, data in ((5, {"reason": ""}), (5, {"reason": "cleanup"}), (3, {"reason": "cleanup"}), (77, {"reason": "cleanup"})):
            self.assertIn("err", await self.post(f"{ROLES}/{role_id}/delete", data))
        self.assertEqual((self.panel.writes, await self.logged()), ([], []))
        self.panel.used.discard(5)
        self.assertNotIn("err", await self.post(f"{ROLES}/5/delete", {"reason": "cleanup"}))
        self.assertEqual(self.panel.writes, [("delete", 5)])
        self.assertEqual(await self.logged(), [("pg_role_delete", 5, "نماینده: cleanup")])

    async def test_a_role_a_reseller_plan_gives_is_not_deleted(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(insert(ResellerPlan).values(name="طلایی", pg_role_id=5))
        self.assertIn("طلایی", (await self.post(f"{ROLES}/5/delete", {"reason": "cleanup"}))["err"][0])
        self.assertEqual(self.panel.writes, [])


class RoleAccessTests(RolePageCase):
    @staticmethod
    def open_items(page: str) -> set[str]:
        """The links the menus mark as the open page."""
        links = re.findall(r"<a [^>]*>", page)
        return {re.search(r'href="([^"]*)"', link).group(1) for link in links if 'aria-current="page"' in link}

    async def assert_refused(self) -> None:
        self.assertEqual((await self.get_page(EDIT)).status_code, 403)
        self.assertEqual((await self.get_page(f"{ROLES}/new")).status_code, 403)
        for path in (ROLES, EDIT, f"{ROLES}/5/delete"):
            self.assertIn("err", await self.post(path, {"name": "x", "reason": "cleanup"}))
        self.assertEqual(self.panel.writes, [])

    async def test_the_owner_finds_the_page_in_the_structure_list_and_leads_back_to_it(self) -> None:
        self.assertIn(f'href="{ROLES}"', (await self.get_page("/pg/structure")).text)
        page = (await self.get_page(ROLES)).text
        self.assertIn('class="page-back" href="/pg/structure"', page)
        self.assertIn(EDIT, page)
        self.assertNotIn(f"{ROLES}/1/", page)
        self.assertNotIn(f"{ROLES}/3/delete", page)

    async def test_an_account_with_every_role_permission_but_not_the_owner_is_refused(self) -> None:
        self.use_account(LIMITED_ROLE)
        self.assertNotIn(f'"{ROLES}"', (await self.get_page("/pg/admins")).text)
        self.assertEqual((await self.get_page(ROLES)).status_code, 303)
        await self.assert_refused()

    async def test_an_account_that_just_lost_the_owner_role_is_refused(self) -> None:
        self.use_account(OWNER_ROLE, live_role=LIMITED_ROLE)
        self.assertNotIn(EDIT, (await self.get_page(ROLES)).text)
        await self.assert_refused()


class ShopRoleAccessTests(PgRoleCase):
    async def test_a_shop_never_reaches_the_roles(self) -> None:
        self.use_role({"admins": {"read": True, "update": True}, "admin_roles": {"read": True, "create": True, "update": True}})
        for path in (ROLES, f"{ROLES}/new", EDIT):
            self.assertEqual((await self.get(path)).status_code, 403, path)
        for path in (ROLES, EDIT, f"{ROLES}/5/delete"):
            answer = await self.post(path, {"name": "x", "reason": "cleanup"})
            self.assertEqual(answer.status_code, 403, path)
