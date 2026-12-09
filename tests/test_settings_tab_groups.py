"""Bot settings tabs are grouped without changing which tabs a role holds."""

from __future__ import annotations

import unittest
from pathlib import Path


from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.settings_tab_groups import (
    FALLBACK_GROUP_KEY,
    group_settings_tabs,
    resolve_merged_tab,
    settings_area_of,
)
from app.services.settings_hub import hub_sections, settings_place
from app.services.users import SETTINGS_TABS

TEMPLATES = Path(__file__).resolve().parents[1] / "app/web/templates"


def _flat_keys(groups) -> list[str]:
    """Every tab key a page can open: plain tabs and the sections of merged tabs."""
    return [s.key for group in groups for tab in group.tabs for s in (tab.sections or (tab,))]


class GroupSettingsTabsTests(unittest.TestCase):
    def test_owner_tabs_are_all_present_exactly_once(self):
        groups = group_settings_tabs(SETTINGS_TABS, "welcome")
        keys = _flat_keys(groups)
        self.assertEqual(sorted(keys), sorted(key for key, _ in SETTINGS_TABS))
        self.assertEqual(len(keys), len(set(keys)))

    def test_shop_owner_tabs_are_all_present_exactly_once(self):
        groups = group_settings_tabs(RESELLER_SETTINGS_TABS, "welcome")
        keys = _flat_keys(groups)
        self.assertEqual(sorted(keys), sorted(key for key, _ in RESELLER_SETTINGS_TABS))
        self.assertEqual(len(keys), len(set(keys)))

    def test_no_group_is_ever_empty_and_the_fallback_is_unused_today(self):
        for tabs in (SETTINGS_TABS, RESELLER_SETTINGS_TABS):
            groups = group_settings_tabs(tabs, "welcome")
            self.assertTrue(all(group.tabs for group in groups))
            self.assertNotIn(FALLBACK_GROUP_KEY, [group.key for group in groups])

    def test_a_role_never_gains_a_tab_it_was_not_given(self):
        subset = [("welcome", "خوش‌آمد"), ("limits", "محدودیت")]
        groups = group_settings_tabs(subset, "welcome")
        self.assertEqual(sorted(_flat_keys(groups)), ["limits", "welcome"])
        self.assertEqual(len(groups), 2)

    def test_unknown_tab_lands_in_the_fallback_group(self):
        tabs = [*SETTINGS_TABS, ("brand_new", "تب تازه")]
        groups = group_settings_tabs(tabs, "brand_new")
        self.assertEqual(groups[-1].key, FALLBACK_GROUP_KEY)
        self.assertEqual([tab.key for tab in groups[-1].tabs], ["brand_new"])
        self.assertTrue(groups[-1].is_active)

    def test_exactly_one_group_is_active_for_a_known_tab(self):
        groups = group_settings_tabs(SETTINGS_TABS, "daily_report")
        active = [group.key for group in groups if group.is_active]
        self.assertEqual(active, ["alerts"])

    def test_unknown_active_tab_activates_no_group(self):
        groups = group_settings_tabs(SETTINGS_TABS, "nope")
        self.assertFalse(any(group.is_active for group in groups))

    def test_labels_come_from_the_tab_list_the_role_received(self):
        groups = group_settings_tabs(RESELLER_SETTINGS_TABS, "bot")
        labels = {tab.key: tab.label for group in groups for tab in group.tabs}
        self.assertEqual(labels["bot"], "ربات اختصاصی")

    def test_empty_input_gives_no_groups(self):
        self.assertEqual(group_settings_tabs([], "welcome"), ())


def _render(template: str, macro: str, *args) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.globals.update(settings_place=settings_place, hub_sections=hub_sections)
    source = (
        "{% from \"" + template + "\" import " + macro + " %}"
        "{{ " + macro + "(" + ", ".join(f"a{i}" for i in range(len(args))) + ") }}"
    )
    return env.from_string(source).render(**{f"a{i}": value for i, value in enumerate(args)})


class SettingsTabsTemplateTests(unittest.TestCase):
    def test_a_settings_page_shows_only_the_sections_of_its_own_entry(self):
        # Groups and tabs are reached from the area's list; the page keeps one row: its own sections.
        groups = group_settings_tabs(SETTINGS_TABS, "colors")
        html = _render("_settings_tabs.html", "settings_tabs", "colors", SETTINGS_TABS, groups)
        self.assertNotIn("settings-tabs-groups", html)
        self.assertEqual(html.count("<nav"), 1)
        self.assertIn('href="/settings?tab=buttons" class=""', html)
        self.assertIn('href="/settings?tab=colors" class="active"', html)
        self.assertNotIn('href="/settings?tab=messages"', html)
        self.assertNotIn('href="/settings?tab=naming"', html)

    def test_a_page_without_sections_has_no_row(self):
        groups = group_settings_tabs(SETTINGS_TABS, "limits")
        self.assertNotIn("<nav", _render("_settings_tabs.html", "settings_tabs", "limits", SETTINGS_TABS, groups))

    def test_shop_page_links_stay_on_the_shop_settings_base(self):
        groups = group_settings_tabs(RESELLER_SETTINGS_TABS, "welcome")
        html = _render(
            "_shop_settings_tabs.html",
            "shop_settings_tabs",
            "welcome",
            RESELLER_SETTINGS_TABS,
            "/shop-settings",
            "/shop-settings",
            groups,
        )
        self.assertIn('href="/shop-settings?tab=appearance"', html)
        self.assertNotIn('href="/settings?tab=', html)
        rows = _render("_settings_hub.html", "settings_hub", hub_sections(groups, "/shop-settings", area_icon="bot"))
        self.assertIn('href="/shop-settings?tab=messages"', rows)
        self.assertNotIn('href="/settings?tab=', rows)

    def test_flat_strip_still_renders_without_groups(self):
        html = _render("_settings_tabs.html", "settings_tabs", "menu", SETTINGS_TABS)
        self.assertNotIn("settings-tabs-groups", html)
        self.assertEqual(html.count("<a "), len(SETTINGS_TABS))

    def test_hostile_labels_are_escaped(self):
        tabs = [("welcome", "x"), ("menu", "<script>alert(1)</script>"), ("appearance", "y")]
        groups = group_settings_tabs(tabs, "menu")
        rows = _render("_settings_hub.html", "settings_hub", hub_sections(groups, "/settings", area_icon="bot"))
        self.assertIn("&lt;script&gt;", rows)
        self.assertNotIn("<script>", rows)
        self.assertNotIn("<script>", _render("_settings_tabs.html", "settings_tabs", "welcome", tabs, groups))


if __name__ == "__main__":
    unittest.main()


class RegroupedLayoutTests(unittest.TestCase):
    def test_owner_tabs_are_grouped_by_what_they_change(self):
        groups = group_settings_tabs(SETTINGS_TABS, "welcome", area="bot")
        layout = {g.label: [t.key for t in g.tabs] for g in groups}
        self.assertEqual(list(layout), ["ظاهر ربات", "متن‌ها", "هشدار و گزارش"])
        self.assertEqual(layout["متن‌ها"], ["messages", "buttons", "screens"])
        self.assertNotIn("links", layout["ظاهر ربات"])
        self.assertNotIn("bot", [k for keys in layout.values() for k in keys])

    def test_customer_and_service_tabs_are_their_own_area(self):
        for tabs in (SETTINGS_TABS, RESELLER_SETTINGS_TABS):
            groups = group_settings_tabs(tabs, "naming", area="customer")
            layout = {g.label: [t.key for t in g.tabs] for g in groups}
            self.assertEqual(layout, {"مشتری": ["links", "limits"], "سرویس": ["delivery", "customer_services", "customer_alerts"]})
            self.assertEqual([g.label for g in groups if g.is_active], ["سرویس"])

    def test_every_tab_is_in_exactly_one_area_and_none_is_lost(self):
        for tabs in (SETTINGS_TABS, RESELLER_SETTINGS_TABS):
            every = group_settings_tabs(tabs, "")
            split = (*group_settings_tabs(tabs, "", area="bot"), *group_settings_tabs(tabs, "", area="customer"))
            keys = lambda groups: sorted(t.key for g in groups for t in g.tabs)  # noqa: E731 - tiny local reader
            self.assertEqual(keys(split), keys(every))
            self.assertEqual(len(keys(split)), len(set(keys(split))))

    def test_customer_services_opens_on_service_settings_before_service_import(self):
        self.assertEqual(resolve_merged_tab("customer_services"), "service_actions")
        for tabs in (SETTINGS_TABS, RESELLER_SETTINGS_TABS):
            groups = group_settings_tabs(tabs, "service_actions", area="customer")
            merged = next(t for g in groups for t in g.tabs if t.key == "customer_services")
            self.assertEqual([s.key for s in merged.sections], ["service_actions", "service_import"])
            self.assertEqual([s.label for s in merged.sections], ["تنظیمات سرویس", "افزودن سرویس قبلی"])

    def test_each_key_names_its_area(self):
        for key in ("customer", "links", "limits", "delivery", "naming", "qr", "guides", "customer_services", "service_import", "customer_alerts"):
            self.assertEqual(settings_area_of(key), "customer", key)
        for key in ("", "welcome", "identity", "messages", "variables", "notifications", "bot", "unknown"):
            self.assertEqual(settings_area_of(key), "bot", key)

    def test_a_reseller_keeps_their_own_bot_in_its_own_group(self):
        groups = group_settings_tabs(RESELLER_SETTINGS_TABS, "bot")
        own = [g for g in groups if [t.key for t in g.tabs] == ["bot"]]
        self.assertEqual([(g.label, g.is_active) for g in own], [("ربات اختصاصی", True)])

    def test_no_label_is_shared_with_the_sidebar_action_centre(self):
        labels = {g.label for g in group_settings_tabs(SETTINGS_TABS, "welcome")}
        self.assertNotIn("اعلان‌ها", labels)
