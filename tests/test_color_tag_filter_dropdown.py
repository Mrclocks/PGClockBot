"""Resellers/users risk-tag filter is a dropdown under the list title — not pills."""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest.mock import MagicMock


ROOT = Path(__file__).resolve().parents[1]


def _render_list_page(template_name: str, path: str, **extra: object) -> str:
    from app.api.app import templates

    request = MagicMock()
    request.url.path = path
    request.query_params = {}
    ctx = {
        "request": request,
        "staff": {"role": "admin", "permissions": ["users", "resellers"]},
        "q": "",
        "color_filter": "",
        "color_tags": [{"key": "red", "hex": "#ff0000", "title_fa": "قرمز"}],
        "filter_href": lambda **_kw: path,
    }
    ctx.update(extra)
    return templates.env.get_template(template_name).render(**ctx)


def _tag_menu(html: str) -> str:
    """The filter menu of the list, opened from the one filter button beside the search box."""
    match = re.search(r'<nav class="row-actions-menu filter-menu-list".*?</nav>', html, re.S)
    assert match, "filter menu is missing"
    return match.group(0)


class ColorTagFilterDropdownTests(unittest.TestCase):
    def test_resellers_offer_the_tag_in_the_filter_menu(self):
        html = _render_list_page("resellers.html", "/resellers")
        self.assertIn('href="/resellers?color=red"', _tag_menu(html))
        self.assertIn("قرمز", _tag_menu(html))
        self.assertNotIn("color-tag-filters", html)

    def test_users_offer_the_tag_in_the_filter_menu(self):
        html = _render_list_page("users.html", "/users", flt="all")
        self.assertIn("قرمز", _tag_menu(html))
        self.assertNotIn("color-tag-filters", html)

    def test_tag_filter_hidden_without_tags(self):
        html = _render_list_page("users.html", "/users", flt="all", color_tags=[])
        self.assertNotIn("data-color-tag-nav", html)

    def test_js_navigates_on_change(self):
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        self.assertIn("data-color-tag-nav", js)
        self.assertIn("window.location.assign", js)

    def test_tag_filter_ds_override_beats_compact_select(self):
        """Only panel-ds fights .ui-select-sm !important; base wrap stays btn-h + capsule."""
        css = (ROOT / "app/web/static/panel.css").read_text(encoding="utf-8")
        ds = (ROOT / "app/web/static/panel-ds.css").read_text(encoding="utf-8")
        js = (ROOT / "app/web/static/panel.js").read_text(encoding="utf-8")
        wrap_block = css.split(".color-tag-select-wrap {", 1)[1].split("}", 1)[0]
        self.assertIn("height: var(--btn-h)", wrap_block)
        self.assertIn("border-radius: var(--control-radius)", wrap_block)
        self.assertNotIn("!important", wrap_block)
        override = ds.split(
            "/* Tag filter in the search row must match the adjacent search .btn", 1
        )[1].split("@media", 1)[0]
        self.assertIn("height: var(--btn-h) !important", override)
        self.assertIn("border-radius: var(--control-radius) !important", override)
        self.assertIn("forceFullHeight", js)
        self.assertIn(
            "color-tag-select",
            js.split("forceFullHeight", 1)[1].split("useSm", 1)[0],
        )
        self.assertIn(".search-bar > .color-tag-select-wrap .ui-select-toggle", (ROOT / "app/web/static/panel-look.css").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
