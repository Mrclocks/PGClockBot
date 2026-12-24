"""Phase 2 — web panel IA: one flat list of areas + Persian chrome."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "app/web/templates/base.html"
JS = ROOT / "app/web/static/panel.js"


def rendered_owner_page() -> str:
    """Base page of an Owner who can open every section."""
    from types import SimpleNamespace

    from app.api.app import templates

    request = SimpleNamespace(query_params={}, url=SimpleNamespace(path="/home"), state=SimpleNamespace())
    staff = {"role": "admin", "permissions": [], "pg_permissions": ["pg_users"]}
    return templates.env.get_template("base.html").render(
        request=request, app_version="t", staff=staff, identity={"kind": "owner"}, is_owner=True)


class Phase2NavTests(unittest.TestCase):
    def test_no_work_mode_tabs(self):
        html = BASE.read_text(encoding="utf-8")
        self.assertNotIn("data-nav-modes", html)
        self.assertNotIn("data-nav-mode-tab", html)
        self.assertNotIn("nav-mode-btn", html)
        self.assertNotIn(">سیستم</button>", html)
        self.assertNotIn(">فروش</button>", html)
        self.assertNotIn('role="tablist"', html)
        self.assertNotIn('role="tabpanel"', html)

    def test_sidebar_lists_the_areas_without_an_accordion(self):
        html = rendered_owner_page()
        self.assertIn("/static/panel-nav-modes.css?v=", html)
        self.assertIn("data-side-nav", html)
        js = JS.read_text(encoding="utf-8")
        for gone in ("data-nav-collapse", "nav-label-toggle", "nav-section"):
            self.assertNotIn(gone, html)
        self.assertNotIn("setOpenSection", js)

    def test_persian_pg_role_chrome(self):
        # The signed-in account and its PasarGuard role head the «تنظیمات» list.
        html = (ROOT / "app/web/templates/panel_settings.html").read_text(encoding="utf-8")
        self.assertNotIn("PG Role:", html)
        self.assertIn("نقش پاسارگارد:", html)

    def test_owner_gates_remain(self):
        from tests.sidebar_view import labels, sidebar

        self.assertIn("کاربران ربات", labels(sidebar("admin", owner=True)["shop"]))
        self.assertNotIn("کاربران ربات", labels(sidebar("admin")["shop"]))

if __name__ == "__main__":
    unittest.main()
