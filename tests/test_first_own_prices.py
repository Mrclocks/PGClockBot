"""Own PAYG prices chosen while someone becomes a representative: request approval, the bot's forms, the web forms."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI

from app.bot.handlers import first_prices_bot as screen
from app.bot.handlers import make_reseller_plan as flow
from app.bot.keyboards import reseller_app_review
from app.db.models import BotUser, ResellerApplication, ResellerPlan, ResellerProfile, Role, ShopPaygPrice
from app.services.resellers import approve_application, format_credentials_message
from app.services.shop_payg_prices import FirstPrices, ShopPrices, plans_by_price, price_history, shop_prices
from tests.test_reseller_approve_idempotent import ApproveIdempotentTests
from tests.test_bot_make_reseller_plan import FakePanel, FakeState, MakeResellerPlanFlowTests

OWNER_STAFF = {"role": "admin", "username": "owner", "org_depth": 0, "org_principal_id": 1}
APPLICANT, APP_ID, PAYG = 9, 1, 2


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class _RequestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await ApproveIdempotentTests.asyncSetUp(self)
        self.addAsyncCleanup(ApproveIdempotentTests.asyncTearDown, self)
        async with self.Session() as session:
            session.add(ResellerPlan(
                id=PAYG, name="<b>usage", plan_kind="subscription", billing_mode="payg", price_per_gb=1000,
                payg_basis="user_traffic", payg_user_price=50, pg_role_id=2, is_active=True, web_permissions='["orders"]',
            ))
            await session.flush()
            (await session.get(ResellerApplication, APP_ID)).plan_id = PAYG
            await session.commit()

    async def prices(self) -> ShopPrices:
        async with self.Session() as session:
            return await shop_prices(session, APPLICANT)


class ApprovalTests(_RequestCase):
    async def approve(self, first: FirstPrices | None) -> dict:
        async with self.Session() as session:
            return await approve_application(
                session, await session.get(ResellerApplication, APP_ID), reviewer_tg=1, first_prices=first
            )

    async def test_the_applicant_starts_at_the_price_chosen_and_reads_it(self) -> None:
        creds = await self.approve(FirstPrices(ShopPrices(700), "owner"))
        self.assertEqual(await self.prices(), ShopPrices(700))
        async with self.Session() as session:
            self.assertEqual([one.changed_by for one in await price_history(session, APPLICANT)], ["owner"])
        text = format_credentials_message(creds).replace("\u200f", "")
        self.assertIn("هر گیگ: 700", text)
        self.assertIn("هر کاربر: 50", text)

    async def test_a_second_approval_changes_nothing(self) -> None:
        await self.approve(FirstPrices(ShopPrices(700), "owner"))
        await self.approve(FirstPrices(ShopPrices(5), "owner"))
        self.assertEqual(await self.prices(), ShopPrices(700))
        self.assertEqual(self.pg.create_calls, 1)

    async def test_without_one_the_packages_price_applies(self) -> None:
        creds = await self.approve(None)
        self.assertTrue((await self.prices()).is_empty)
        self.assertIn("هر گیگ: 1٬000", format_credentials_message(creds).replace("\u200f", ""))


    async def test_a_shop_that_opens_again_reads_the_own_price_it_kept(self) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=APPLICANT, is_active=False))
            session.add(ShopPaygPrice(shop_id=APPLICANT, price_per_gb=700, changed_by="owner"))
            await session.commit()
        creds = await self.approve(None)
        self.assertEqual(await self.prices(), ShopPrices(700))
        self.assertIn("هر گیگ: 700", format_credentials_message(creds).replace("\u200f", ""))


class WebApprovalTests(_RequestCase):
    async def post(self, staff: dict, form: dict) -> str:
        from app.api.reseller_pages import register_reseller_pages

        app = FastAPI()

        async def db():
            async with self.Session() as session:
                yield session

        register_reseller_pages(app, render=None, require_admin=lambda: staff, get_db=db)
        route = next(r for r in app.routes if getattr(r, "path", "") == "/resellers/applications/{app_id}/approve")
        with patch("app.api.reseller_pages.tell_applicant_approved", AsyncMock(return_value=True)), \
                patch("app.api.reseller_pages.remove_review_cards", AsyncMock()), \
                patch("app.api.reseller_pages._require_rep_mgmt"):
            async with self.Session() as session:
                answer = await route.endpoint(
                    app_id=APP_ID, request=SimpleNamespace(form=AsyncMock(return_value=form)), staff=staff, session=session
                )
        return answer.headers["location"]

    async def test_only_the_owner_sets_it_and_a_bad_price_approves_nothing(self) -> None:
        for staff, form in (
            ({"role": "admin", "username": "helper"}, {"own_price_per_gb": "700"}), (OWNER_STAFF, {"own_price_per_gb": "-1"}),
        ):
            self.assertIn("err=", await self.post(staff, form))
        self.assertEqual(self.pg.create_calls, 0)
        self.assertIn("ok=", await self.post(OWNER_STAFF, {"own_price_per_gb": "۷۰۰", "own_user_price": ""}))
        self.assertEqual(await self.prices(), ShopPrices(700))


class BotApprovalTests(_RequestCase):
    def setUp(self) -> None:
        for gate in (
            patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)),
            patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)),
        ):
            gate.start()
            self.addCleanup(gate.stop)
        self.state = FakeState()

    async def tap(self, handler, data: str, role: str = Role.ADMIN.value) -> SimpleNamespace:
        callback = SimpleNamespace(data=data, answer=AsyncMock(), message=None, bot=None)
        async with self.Session() as session:
            await handler(callback, state=self.state, session=session, db_user=BotUser(id=1, telegram_id=1, role=role))
        return callback

    async def type(self, text: str) -> SimpleNamespace:
        message = SimpleNamespace(text=text, answer=AsyncMock())
        async with self.Session() as session:
            with patch.object(screen, "finish_text_step", AsyncMock()) as shown:
                await screen.keep_first_price(
                    message, self.state, session=session, db_user=BotUser(id=1, telegram_id=1, role=Role.ADMIN.value)
                )
        message.shown = shown
        return message

    async def test_the_request_offers_it_for_a_usage_package_that_may_be_approved(self) -> None:
        wanted = f"adm:resapp:rate:{APP_ID}"
        self.assertIn(wanted, _callbacks(reseller_app_review(APP_ID, own_prices=True)))
        self.assertNotIn(wanted, _callbacks(reseller_app_review(APP_ID)))
        self.assertNotIn(wanted, _callbacks(reseller_app_review(APP_ID, own_prices=True, allow_approve=False)))

    async def test_typed_prices_are_used_by_the_approval(self) -> None:
        await self.tap(screen.open_for_request, f"adm:resapp:rate:{APP_ID}")
        await self.tap(screen.ask_first_price, "fprice:g")
        self.assertEqual(self.state.state, screen.FirstPriceStates.typing)
        refused = await self.type("0")
        refused.answer.assert_awaited_once()
        shown = await self.type("۷۰۰")
        self.assertNotIn("<b>usage", shown.shown.await_args.kwargs["text"])
        self.assertEqual(self.state.state, screen.FirstPriceStates.choosing)
        with patch("app.bot.handlers.admin.tell_applicant_approved", AsyncMock(return_value=True)), \
                patch("app.bot.handlers.admin._finish_resapp", AsyncMock()):
            await self.tap(screen.approve_with_prices, screen.APPROVE)
        self.assertEqual(await self.prices(), ShopPrices(700))

    async def test_nobody_but_an_admin_opens_it_and_a_closed_form_approves_nothing(self) -> None:
        await self.tap(screen.open_for_request, f"adm:resapp:rate:{APP_ID}", role=Role.USER.value)
        self.assertEqual(self.state.data, {})
        callback = await self.tap(screen.approve_with_prices, screen.APPROVE)
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.assertEqual(self.pg.create_calls, 0)


class BotCreationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = MakeResellerPlanFlowTests.asyncSetUp
    asyncTearDown = MakeResellerPlanFlowTests.asyncTearDown
    _ask = MakeResellerPlanFlowTests._ask
    _choose = MakeResellerPlanFlowTests._choose
    _auto_name = MakeResellerPlanFlowTests._auto_name
    _profile = MakeResellerPlanFlowTests._profile

    async def test_the_new_representative_keeps_the_price_chosen_beside_its_name(self) -> None:
        state, _ = await self._ask()
        panel = FakePanel()
        callback = await self._choose(state, "mkres:p:3", panel)
        self.assertIn(flow.PRICES_CALLBACK, _callbacks(callback.message.answer.await_args.kwargs["reply_markup"]))
        await state.update_data(**{flow.PRICES_KEY: {"price_per_gb": 700}})
        await self._auto_name(state, panel)
        async with self.Session() as session:
            self.assertEqual(await shop_prices(session, 5), ShopPrices(700))

    async def test_a_representative_without_a_package_is_not_offered_it(self) -> None:
        state, _ = await self._ask()
        callback = await self._choose(state, "mkres:p:0", FakePanel())
        self.assertNotIn(flow.PRICES_CALLBACK, _callbacks(callback.message.answer.await_args.kwargs["reply_markup"]))


class FormFieldTests(unittest.TestCase):
    def test_a_price_is_asked_only_for_the_packages_that_bill_it(self) -> None:
        plans = [
            ResellerPlan(id=1, billing_mode="fixed"), ResellerPlan(id=2, billing_mode="payg", price_per_gb=5),
            ResellerPlan(id=3, billing_mode="payg", payg_basis="user", payg_user_price=5),
        ]
        self.assertEqual(plans_by_price([*plans, *plans]), {"price_per_gb": [2], "user_price": [3], "unlimited_price": []})


if __name__ == "__main__":
    unittest.main()
