"""Loyalty page must render with wheel context; status pages match panel design."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock


from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.formatting import format_money
from app.services.message_variables import template_variable_specs
from app.services.web_numbers import WEB_NUMBER_FILTERS
from tests.postgres_support import scoped_async_engine

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "app/web/templates"
LOYALTY_PAGES = ROOT / "app/api/loyalty_pages.py"
CSS = ROOT / "app/web/static/panel.css"


def _jinja_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.filters["num"] = (
        lambda v: f"{int(v):,}".replace(",", "٬") if v is not None else "۰"
    )
    env.filters["gb"] = lambda v: str(v)
    env.filters["money"] = format_money
    env.filters.update({name: WEB_NUMBER_FILTERS[name] for name in ("date", "datetime", "month", "fa")})
    env.globals["template_variable_specs"] = template_variable_specs
    return env


def _base_loyalty_ctx(**extra):
    req = MagicMock()
    req.url.path = "/loyalty"
    req.query_params = {}
    ctx = {
        "request": req,
        "staff": {"role": "admin", "permissions": ["loyalty"]},
        "tab": "overview",
        "metrics": {
            "total_referrals": 0,
            "qualified_referrals": 0,
            "points_issued": 0,
            "points_redeemed": 0,
            "wallet_credits_issued": 0,
            "active_rewards": 0,
            "top_referrers": [],
        },
        "rules": [],
        "rewards": [],
        "tiers": [],
        "txs": [],
        "event_labels": {},
        "reward_type_labels": {},
        "loyalty_enabled": "1",
        "wallet_rate": "100",
        "is_platform_admin": True,
        "flash_ok": None,
        "flash_err": None,
        "flash_msg": None,
        "open_loyalty_settings": False,
        "loyalty_settings_tab": "club",
        "values": {},
        "referral_tab_groups": [],
        "referral_groups": {},
        "referral_text_action": "",
        "app_version": "9.0.0",
        "pwa_name": "MrClockBot",
        "tickets_unread": 0,
        "inbox_alert": False,
        "lucky_wheel_enabled": "0",
        "lucky_wheel_spin_cost_points": 10,
        "lucky_wheel_daily_limit": 3,
        "lucky_wheel_cooldown_seconds": 0,
        "lucky_wheel_free_spins_daily": 0,
        "loyalty_submenu_order": "loy_referral,loy_points,loy_rewards,loy_wheel,loy_history",
        "wheel_prizes": [],
        "wheel_spins": [],
        "wheel_prize_type_labels": {"none": "خالی", "points": "امتیاز"},
    }
    ctx.update(extra)
    return ctx


class LoyaltyPageRenderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from app.db import Base
        import app.db.models  # noqa: F401

        self._tmpdir = tempfile.TemporaryDirectory()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self._tmpdir.cleanup()

    def test_each_top_referrer_is_a_row_with_the_name_and_the_number_of_invites(self):
        ctx = _base_loyalty_ctx()
        ctx["metrics"]["top_referrers"] = [{"user_id": 7, "label": "<b>سارا</b>", "count": 1200}]
        html = _jinja_env().get_template("loyalty.html").render(**ctx)
        self.assertIn("&lt;b&gt;سارا&lt;/b&gt;", html)
        self.assertIn("1٬200 دعوت", html)
        self.assertNotIn("هنوز دعوتی نیست.", html)

    def test_handler_passes_wheel_context_keys(self):
        src = LOYALTY_PAGES.read_text(encoding="utf-8")
        self.assertIn("_wheel_panel_context", src)
        self.assertIn('"wheel_metrics"', src)
        self.assertIn('"wheel_prizes"', src)
        self.assertIn('"wheel_spins"', src)
        self.assertIn('"lucky_wheel_enabled"', src)
        self.assertIn('"loyalty_submenu_order"', src)
        self.assertIn('"wheel_prize_type_labels"', src)

    async def test_wheel_panel_context_shape(self):
        from app.api.loyalty_pages import _wheel_panel_context

        async with self.Session() as session:
            ctx = await _wheel_panel_context(session, reseller_id=None)
        for key in (
            "wheel_metrics",
            "lucky_wheel_enabled",
            "lucky_wheel_spin_cost_points",
            "lucky_wheel_daily_limit",
            "lucky_wheel_gap",
            "lucky_wheel_free_spins_daily",
            "loyalty_submenu_order",
            "wheel_prizes",
            "wheel_spins",
            "wheel_prize_type_labels",
        ):
            self.assertIn(key, ctx)
        self.assertEqual((ctx["lucky_wheel_gap"].value, ctx["lucky_wheel_gap"].unit), (0, "hours"))
        self.assertEqual(ctx["wheel_chances"], {})
        self.assertIn("wheel_enabled", ctx["wheel_metrics"])
        self.assertIn("active_prizes", ctx["wheel_metrics"])
        self.assertIn("total_spins", ctx["wheel_metrics"])

    async def test_a_service_prize_whose_plan_was_disabled_gets_no_chance(self):
        from app.api.loyalty_pages import _wheel_panel_context
        from app.db.models import LuckyWheelPrize, Plan
        from app.services.lucky_wheel import PRIZE_SERVICE

        async with self.Session() as session:
            session.add(Plan(id=1, name="هدیه", price=100, data_limit_gb=5, duration_days=30, is_active=False))
            session.add_all([
                LuckyWheelPrize(id=1, label="امتیاز", prize_type="points", prize_value=10, weight=10),
                LuckyWheelPrize(id=2, label="سرویس", prize_type=PRIZE_SERVICE, prize_value=1, weight=10),
            ])
            await session.commit()
            ctx = await _wheel_panel_context(session, reseller_id=None)
        self.assertEqual(ctx["wheel_chances"], {1: "۱۰۰٪"})

    def test_loyalty_template_renders_with_full_wheel_context(self):
        env = _jinja_env()
        tpl = env.get_template("loyalty.html")
        html = tpl.render(
            **_base_loyalty_ctx(
                wheel_metrics={
                    "wheel_enabled": True,
                    "active_prizes": 2,
                    "total_spins": 5,
                    "spin_cost": 10,
                },
                lucky_wheel_enabled="1",
            )
        )
        self.assertIn("باشگاه مشتریان", html)
        self.assertIn("چرخ شانس", html)
        self.assertIn("2 بخش · 5 چرخش", html)

    def test_loyalty_template_safe_without_wheel_metrics(self):
        env = _jinja_env()
        tpl = env.get_template("loyalty.html")
        html = tpl.render(**_base_loyalty_ctx())
        self.assertIn("خاموش", html)


class PanelStatusPageTests(unittest.TestCase):
    def test_status_template_exists_and_renders(self):
        env = _jinja_env()
        tpl = env.get_template("panel_status.html")
        html = tpl.render(
            code=500,
            title="خطای داخلی سرور",
            message="مشکلی پیش آمد.",
            ref="abc12345",
            primary_href="/login",
            primary_label="صفحه ورود",
            secondary_href="/logout",
            secondary_label="خروج",
            app_version="9.0.0",
            pwa_name="MrClockBot",
        )
        self.assertIn("panel-status", html)
        self.assertIn("panel-status-card", html)
        self.assertIn("خطای داخلی سرور", html)
        self.assertIn("abc12345", html)
        self.assertIn(">ref<", html)
        self.assertIn("fonts.css", html)
        self.assertIn("panel.css", html)

    def test_status_css_tokens(self):
        css = CSS.read_text(encoding="utf-8")
        self.assertIn(".panel-status {", css)
        self.assertIn(".panel-status-brand {", css)
        self.assertIn("@keyframes panel-status-in", css)


if __name__ == "__main__":
    unittest.main()
