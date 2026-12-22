"""Source of a page family that spans several modules, for the older tests that read it as text."""

from __future__ import annotations

from pathlib import Path

API = Path(__file__).resolve().parents[1] / "app" / "api"
FAMILIES = {
    "app": ("app", "login_pages", "platform_settings_pages"),
    "pg_pages": ("pg_page_common", "pg_pages", "pg_user_pages", "pg_catalog_pages", "pg_node_pages", "pg_admin_pages"),
    "reseller_pages": ("reseller_page_forms", "reseller_pages", "reseller_edit_pages", "reseller_plan_pages"),
}


def family_source(name: str) -> str:
    return "\n".join((API / f"{module}.py").read_text(encoding="utf-8") for module in FAMILIES[name])
