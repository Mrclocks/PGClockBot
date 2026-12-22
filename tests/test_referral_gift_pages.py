"""Invite gift page: permission, shop isolation of decisions, safe form errors, navigation and escaping."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from jinja2 import ChainableUndefined
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.app import templates
from app.api.referral_gift_pages import register_referral_gift_pages
from app.db.models import Base, BotUser, RewardGrant, ShopStaffAction
from app.services.marketing_nav import marketing_groups, marketing_sections
from app.services.referral_gift_settings import DEFAULTS, load_settings
from app.services.reward_grant_review import GrantRow
from app.services.reward_grants import SOURCE_LABELS, STATUS_LABELS, grant_amount_label
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B, CUSTOMER = 5, 6, 9
NOW = datetime.now(timezone.utc)
SHOP_STAFF = {"role": "reseller", "bot_user_id": SHOP_A, "permissions": ["referral_gifts"]}
NO_PERMISSION_STAFF = {"role": "reseller", "bot_user_id": SHOP_A, "permissions": ["cashback"]}
VALID_SETTINGS = {
    "enabled": "1", "inviter_kind": "volume", "inviter_amount": "5", "invitee_kind": "duration",
    "invitee_amount": "7", "min_order": "0", "hold_hours": "48", "expire_days": "30", "monthly_cap": "10",
}


def _grant(grant_id: int, shop_id: int, status: str) -> RewardGrant:
    return RewardGrant(
        id=grant_id, shop_id=shop_id, user_id=CUSTOMER, source="referral_inviter", issue_key=f"k{grant_id}",
        kind="volume", amount=5, status=status, available_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=10), apply_started_at=NOW - timedelta(hours=1),
    )


class PageRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=5, referral_code="a", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=6, referral_code="b", role="reseller"),
                BotUser(id=CUSTOMER, telegram_id=9, referral_code="c"),
            ])
            await session.flush()
            session.add_all([_grant(1, SHOP_A, "review"), _grant(2, SHOP_B, "review"), _grant(3, SHOP_A, "available")])
            await session.commit()
        self.staff: dict[str, Any] = dict(SHOP_STAFF)
        self.rendered: list[dict[str, Any]] = []
        owner = patch("app.services.referral_gift_settings.shop_owner_id",
                      side_effect=lambda staff: staff.get("bot_user_id"))
        owner.start()
        self.addCleanup(owner.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    def app(self) -> FastAPI:
        app = FastAPI()

        def render(request: Request, name: str, context: dict[str, Any]) -> HTMLResponse:
            self.rendered.append(context)
            return HTMLResponse(name)

        async def get_db():  # noqa: ANN202 - FastAPI dependency generator
            async with self.Session() as session:
                yield session

        register_referral_gift_pages(app, render=render, require_staff=lambda: self.staff, get_db=get_db)
        return app

    async def request(self, method: str, path: str, data: dict[str, str] | None = None) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://panel") as client:
            return await client.request(method, path, data=data)

    async def status_of(self, grant_id: int) -> str:
        async with self.Session() as session:
            return str(await session.scalar(select(RewardGrant.status).where(RewardGrant.id == grant_id)))

    async def test_page_lists_only_this_shops_gifts(self) -> None:
        response = await self.request("GET", "/referral-gifts")
        self.assertEqual(response.status_code, 200)
        context = self.rendered[-1]
        self.assertEqual([row.grant.id for row in context["rows"]], [1])
        values = {cell["label"]: cell["value"] for cell in context["filter_cells"]}
        self.assertEqual((values["نیاز به بررسی"], values["آمادهٔ استفاده"]), ("۱", "۱"))

    async def test_unknown_filter_falls_back_to_review(self) -> None:
        await self.request("GET", "/referral-gifts?filter=drop")
        self.assertEqual(self.rendered[-1]["active_filter"], "review")

    async def test_staff_without_the_permission_is_sent_home_and_changes_nothing(self) -> None:
        self.staff = dict(NO_PERMISSION_STAFF)
        for method, path, data in (("GET", "/referral-gifts", None),
                                   ("POST", "/referral-gifts/settings", VALID_SETTINGS),
                                   ("POST", "/referral-gifts/1/resolve", {"outcome": "applied"})):
            with self.subTest(path=path):
                response = await self.request(method, path, data)
                self.assertEqual((response.status_code, response.headers["location"]), (303, "/home"))
        self.assertEqual(await self.status_of(1), "review")
        async with self.Session() as session:
            self.assertEqual(await load_settings(session, SHOP_A), DEFAULTS)

    async def test_a_shop_cannot_decide_another_shops_gift(self) -> None:
        response = await self.request("POST", "/referral-gifts/2/resolve", {"outcome": "applied", "filter": "review"})
        self.assertEqual(response.status_code, 303)
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.status_of(2), "review")

    async def test_decision_is_recorded_once_with_an_audit_entry(self) -> None:
        first = await self.request("POST", "/referral-gifts/1/resolve", {"outcome": "applied", "filter": "review"})
        second = await self.request("POST", "/referral-gifts/1/resolve", {"outcome": "returned"})
        self.assertIn("ok=", first.headers["location"])
        self.assertIn("filter=review", first.headers["location"])
        self.assertIn("err=", second.headers["location"])
        self.assertEqual(await self.status_of(1), "applied")
        async with self.Session() as session:
            actions = (await session.scalars(select(ShopStaffAction.action))).all()
        self.assertEqual(list(actions), ["gift_mark_applied"])

    async def test_settings_are_saved_for_this_shop_only(self) -> None:
        response = await self.request("POST", "/referral-gifts/settings", VALID_SETTINGS)
        self.assertIn("ok=", response.headers["location"])
        async with self.Session() as session:
            self.assertTrue((await load_settings(session, SHOP_A)).gives_anything)
            self.assertEqual(await load_settings(session, SHOP_B), DEFAULTS)

    async def test_out_of_range_settings_show_a_safe_error(self) -> None:
        response = await self.request("POST", "/referral-gifts/settings", {**VALID_SETTINGS, "inviter_amount": "9999"})
        self.assertIn("err=", response.headers["location"])
        async with self.Session() as session:
            self.assertEqual(await load_settings(session, SHOP_A), DEFAULTS)


class NavigationTests(unittest.TestCase):
    def test_club_group_offers_invite_gifts_only_when_allowed(self) -> None:
        with patch("app.services.marketing_nav.referral_gift_scope", return_value=SHOP_A):
            sections = marketing_sections({"role": "reseller", "permissions": []})
        club = [g for g in marketing_groups(sections) if g.key == "club"]
        self.assertEqual([s.href for s in club[0].sections], ["/referral-gifts"])
        with patch("app.services.marketing_nav.referral_gift_scope", side_effect=PermissionError):
            denied = marketing_sections({"role": "reseller", "permissions": []})
        self.assertNotIn("/referral-gifts", [s.href for s in denied])


class TemplateTests(unittest.TestCase):
    def render(self, rows: list[GrantRow], active: str = "review") -> str:
        env = templates.env.overlay(undefined=ChainableUndefined)
        return env.get_template("referral_gifts.html").render(
            request=SimpleNamespace(query_params={}, url=SimpleNamespace(path="/referral-gifts"), cookies={}),
            staff={"role": "admin"}, settings=DEFAULTS, rows=rows, active_filter=active, filter_cells=[],
            kind_units={"volume": "گیگابایت", "duration": "روز"}, max_amount={"volume": 500, "duration": 365},
            max_hold_hours=2160, max_expire_days=365, max_monthly_cap=1000, status_labels=STATUS_LABELS,
            source_labels=SOURCE_LABELS, amount_label=grant_amount_label, csrf_token="t",
        )

    def test_customer_and_service_names_are_escaped(self) -> None:
        grant = _grant(7, SHOP_A, "review")
        grant.created_at = NOW
        html = self.render([GrantRow(grant=grant, customer="<b>x</b>", service="<i>s</i>", needs_decision=True)])
        self.assertNotIn("<b>x</b>", html)
        self.assertNotIn("<i>s</i>", html)
        self.assertIn('action="/referral-gifts/7/resolve"', html)

    def test_settled_gifts_offer_no_decision(self) -> None:
        grant = _grant(8, SHOP_A, "applied")
        grant.created_at = NOW
        html = self.render([GrantRow(grant=grant, customer="c", service=None, needs_decision=False)], "applied")
        self.assertNotIn("/referral-gifts/8/resolve", html)


if __name__ == "__main__":
    unittest.main()
