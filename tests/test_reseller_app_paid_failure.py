"""A paid reseller application whose auto-activation fails stays approvable and tells staff why."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from aiogram.types import InputRichBlockButtons, InputRichBlockTable
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    Order,
    OrderStatus,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerPlan,
)
from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.reseller_app_notices import ApplicationNotice, ApplicationStage, application_notice_card
from app.services.resellers import (
    APP_IN_PROGRESS,
    PanelOutcomeUnknown,
    approve_application,
    mark_application_paid,
)
from tests.postgres_support import scoped_async_engine
from tests.pg_role_fakes import as_owner_account


class FlakyPasarGuard:
    """Fails ``create_admin`` with the queued errors, then succeeds."""

    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)
        self.create_calls = 0
        as_owner_account(self)

    async def create_admin(self, payload: dict) -> dict:
        self.create_calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"id": self.create_calls, "username": payload["username"]}

    async def get_admin(self, username: str) -> dict:
        return {"username": username}

    async def modify_admin(self, username: str, payload: dict) -> dict:
        return {"username": username, **payload}


class RoutesLikePasarGuard(PasarGuardClient):
    """Answers like a real panel: no GET route for one admin, so a direct lookup is 405."""

    def __init__(self) -> None:
        super().__init__(username="owner", password="x")
        self.created: list[str] = []

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        if method == "GET" and path == "/api/admin":
            return {"id": 1, "username": "owner", "role": {"id": 1, "name": "Owner", "is_owner": True}}
        if method == "GET" and path.startswith("/api/admin/"):
            raise PasarGuardError("method not allowed", 405)
        if method == "GET" and path == "/api/admins":
            return {"admins": [{"id": 1, "username": "owner"}]}
        if method == "POST" and path == "/api/admin":
            self.created.append(kwargs["json"]["username"])
            return {"id": 2, "username": kwargs["json"]["username"]}
        raise AssertionError(f"unexpected {method} {path}")


class PaidApplicationFailureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(
                    id=9, telegram_id=99, referral_code="u9", role="user",
                    wallet_balance=0, full_name="<b>SID</b>",
                ),
                ResellerPlan(
                    id=1, name="طلایی <i>", plan_kind="subscription", billing_mode="fixed",
                    duration_days=30, included_users=5, included_gb=50, price=500_000,
                    create_pg_admin=True, pg_role_id=2, is_active=True,
                    web_permissions='["orders"]',
                ),
                ResellerApplication(
                    id=1, user_id=9, plan_id=1,
                    status=ResellerApplicationStatus.PENDING_PAYMENT.value, order_id=81,
                ),
                Order(
                    id=81, user_id=9, plan_id=None, amount=500_000,
                    status=OrderStatus.PAID.value, note="reseller_app:1",
                ),
            ])
            await session.commit()
        self.patches = [
            patch("app.services.billing_suspend._set_admin_enabled", AsyncMock()),
            patch("app.services.pg_admin_subscription.assert_new_admin_fits_owner_budget", AsyncMock()),
            patch("app.services.pg_admin_subscription.assert_child_growth_fits", AsyncMock()),
            patch("app.services.resellers.get_reseller_panel_base_url", AsyncMock(return_value="https://panel.example")),
            patch("app.services.resellers.get_reseller_pg_panel_base_url", AsyncMock(return_value="")),
            patch("app.services.secret_box.encrypt_secret", return_value="enc"),
            patch("app.services.web_auth.hash_password", return_value="hash"),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        await self.engine.dispose()

    def _use_panel(self, pg: FlakyPasarGuard) -> None:
        p = patch("app.services.pasarguard.get_pg", return_value=pg)
        p.start()
        self.patches.append(p)

    async def test_panel_refusal_lets_admin_approve_right_away(self) -> None:
        pg = FlakyPasarGuard(PasarGuardError("bad role", 422, {"detail": "role not found"}))
        self._use_panel(pg)
        async with self.Session() as session:
            order = await session.get(Order, 81)
            await mark_application_paid(session, order)
            self.assertTrue(order.__dict__.get("_reseller_app_error"))
            app = await session.get(ResellerApplication, 1)
            await session.refresh(app)
            self.assertEqual(app.status, ResellerApplicationStatus.AWAITING_APPROVAL.value)

            creds = await approve_application(session, app, reviewer_tg=1)
            self.assertTrue(creds.get("pg_username"))
            self.assertEqual(pg.create_calls, 2)

    async def test_unknown_panel_outcome_keeps_application_claimed(self) -> None:
        pg = FlakyPasarGuard(PasarGuardError("timeout", None))
        self._use_panel(pg)
        async with self.Session() as session:
            order = await session.get(Order, 81)
            await mark_application_paid(session, order)
            app = await session.get(ResellerApplication, 1)
            await session.refresh(app)
            self.assertEqual(app.status, ResellerApplicationStatus.PROVISIONING.value)

            with self.assertRaises(ValueError) as caught:
                await approve_application(session, app, reviewer_tg=1)
            self.assertEqual(str(caught.exception), APP_IN_PROGRESS)
            self.assertEqual(pg.create_calls, 1)

    async def test_server_error_is_treated_as_unknown_outcome(self) -> None:
        pg = FlakyPasarGuard(PasarGuardError("bad gateway", 502))
        self._use_panel(pg)
        async with self.Session() as session:
            app = await session.get(ResellerApplication, 1)
            app.status = ResellerApplicationStatus.AWAITING_APPROVAL.value
            await session.commit()
            with self.assertRaises(PanelOutcomeUnknown):
                await approve_application(session, app, reviewer_tg=1)

    async def test_paid_application_with_chosen_name_activates_under_that_name(self) -> None:
        pg = RoutesLikePasarGuard()
        self._use_panel(pg)
        async with self.Session() as session:
            app = await session.get(ResellerApplication, 1)
            app.requested_username = "sidshop"
            await session.commit()
            order = await session.get(Order, 81)
            await mark_application_paid(session, order)
            self.assertIsNone(order.__dict__.get("_reseller_app_error"))
            creds = order.__dict__.get("_reseller_app_creds")
            app = await session.get(ResellerApplication, 1)
            await session.refresh(app)
        self.assertEqual(app.status, ResellerApplicationStatus.APPROVED.value)
        self.assertEqual(pg.created, ["sidshop"])
        self.assertEqual(creds["pg_username"], "sidshop")

    async def _paid_card(self, **extra: Any):
        async with self.Session() as session:
            order = await session.get(Order, 81)
            user = await session.get(BotUser, 9)
            user.username = "sid_9"
            app = await session.get(ResellerApplication, 1)
            app.requested_username = "sidshop"
            await session.commit()
            return await application_notice_card(
                session, ApplicationNotice(ApplicationStage.PAID, 1, user, order=order, **extra)
            )

    async def test_admin_notice_text_shows_details_and_escapes_names(self) -> None:
        text = (await self._paid_card(error="ساخت ادمین ناموفق <x>")).text()
        self.assertIn("#81", text)
        self.assertIn("طلایی &lt;i&gt;", text)
        self.assertIn("&lt;b&gt;SID&lt;/b&gt;", text)
        self.assertIn("ثابت", text)
        self.assertIn("<code>sidshop</code>", text)
        self.assertIn("<code>99</code>", text)
        self.assertIn("ساخت ادمین ناموفق &lt;x&gt;", text)
        self.assertNotIn("<i>", text)

    async def test_admin_notice_rich_has_copy_buttons_for_ids_and_names(self) -> None:
        rich = (await self._paid_card()).rich()
        copied = [
            button.copy_text.text
            for block in rich.blocks
            if isinstance(block, InputRichBlockButtons)
            for button in block.buttons
        ]
        self.assertEqual(sorted(copied), ["99", "@sid_9", "sidshop"])
        self.assertTrue(any(isinstance(block, InputRichBlockTable) for block in rich.blocks))

    async def test_new_request_card_escapes_hostile_names_and_awaits_review(self) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, 9)
            card = await application_notice_card(session, ApplicationNotice(ApplicationStage.NEW, 1, user))
        text = card.text()
        self.assertIn("درخواست نمایندگی جدید", text)
        self.assertIn("طلایی &lt;i&gt;", text)
        self.assertIn("&lt;b&gt;SID&lt;/b&gt;", text)
        self.assertIn("منتظر تأیید شما", text)
        self.assertNotIn("<i>", text)

    async def test_activated_notice_names_the_panel_login_but_never_the_password(self) -> None:
        async with self.Session() as session:
            order = await session.get(Order, 81)
            user = await session.get(BotUser, 9)
            card = await application_notice_card(session, ApplicationNotice(
                ApplicationStage.APPROVED, 1, user, order=order,
                creds={"pg_username": "shop_ab12", "pg_password": "secret-pass", "web_password": "w-secret"},
            ))
        text = card.text()
        self.assertIn("<code>shop_ab12</code>", text)
        self.assertNotIn("secret-pass", text)
        self.assertNotIn("w-secret", text)

if __name__ == "__main__":
    unittest.main()
