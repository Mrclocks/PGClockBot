"""A settings switch taught by a guide page links to it instead of folding a long help behind «راهنما»."""

from __future__ import annotations

import re
import unittest

from app.services.guide_catalog import help_href
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, SETTINGS_TABS, TAB_SETTING_GROUPS
from tests.test_message_variables_entry import OWNER, _page

GATEWAY_GROUP = "درگاه آنلاین API"
OTHER_GROUP = "بزن به کارت"


def _switch_help(html: str, key: str) -> str:
    """The copy block (title and help) of the switch that posts ``s_<key>``."""
    before = html.split(f'name="s_{key}"', 1)[0]
    return before.rsplit("ui-switch-copy", 1)[1]


def _guide_links(block: str) -> list[str]:
    return re.findall(r'<a class="setting-help-link"[^>]*>', block)


class SettingGuideLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.href = help_href("payment-gateways")

    def _settings_page(self) -> str:
        tab_groups = TAB_SETTING_GROUPS["payment"]
        return _page(
            "settings.html", "/settings", OWNER, query=b"tab=payment", tabs=SETTINGS_TABS, tab="payment",
            is_panel_settings=False, groups={name: SETTING_GROUPS[name] for name in tab_groups},
            tab_groups=tab_groups, values=dict(DEFAULT_SETTINGS),
        )

    def test_gateway_switch_opens_the_gateway_guide_in_a_new_tab(self) -> None:
        block = _switch_help(self._settings_page(), "pay_psp_enabled")
        [link] = _guide_links(block)
        self.assertIn(f'href="{self.href}"', link)
        self.assertIn('target="_blank"', link)
        self.assertIn('rel="noopener"', link)
        self.assertIn("aria-label=", link)
        self.assertNotIn("setting-help-summary", block)

    def test_other_switches_show_their_help_as_one_line(self) -> None:
        block = _switch_help(self._settings_page(), "pay_bbc_enabled")
        self.assertEqual(_guide_links(block), [])
        self.assertIn('<small class="muted">', block)

    def test_the_settings_modal_section_header_links_to_the_guide_too(self) -> None:
        html = _page(
            "_domain_settings_form.html", "/finance", OWNER, settings_form_action="/settings",
            tab_groups=[GATEWAY_GROUP, OTHER_GROUP], groups=SETTING_GROUPS, values=dict(DEFAULT_SETTINGS),
        )
        gateway = _switch_help(html, "pay_psp_enabled")
        [link] = _guide_links(gateway)
        self.assertIn(f'href="{self.href}"', link)
        self.assertNotIn("setting-help-summary", gateway)
        self.assertEqual(_guide_links(_switch_help(html, "pay_bbc_enabled")), [])


if __name__ == "__main__":
    unittest.main()
