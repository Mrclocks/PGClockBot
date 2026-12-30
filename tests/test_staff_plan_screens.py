"""The web page, the bot screens and the Mini App window where staff move a customer's service to another plan."""

from __future__ import annotations

import secrets
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from fastapi import FastAPI

from app.api.app import render
from app.api.customer_plan_pages import BAD_FORM, register_customer_plan_pages
from app.api.miniapp_staff_plans import register_miniapp_staff_plans
from app.bot.handlers import staff_plan_change_bot as bot
from app.bot.handlers.admin_settings import SECTIONS as OWNER_SECTIONS
from app.bot.handlers.reseller_settings import SECTIONS as SHOP_SECTIONS
from app.db.models import BotUser
from app.services.authz import authz_from_shop_perm_list
from app.services.no_other_plan import CATEGORY_CLOSED, ONLY_PLAN
from app.services.staff_plan_change import ALREADY_DONE
from tests.test_no_other_plan import CATEGORY_OPEN, SETTING_PAGE, leave_alone
from tests.test_service_plan_change import BIG, CHEAP
from tests.test_staff_plan_change import OWNER, StaffChangeCase

PAGE = "/users/1/services/1/plan"
SHOP_STAFF = {"role": "reseller", "reseller_id": 77, "user_id": 77, "username": "shop"}


class WebCase(StaffChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.staff = OWNER
        self.asked: list[str] = []
        app = FastAPI()

        def require_perm(permission: str):
            self.asked.append(permission)
            return lambda: self.staff

        async def get_db():
            yield self.session

        register_customer_plan_pages(app, render=render, require_perm=require_perm, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://panel.test")
        self.addAsyncCleanup(self.client.aclose)

    async def send(self, **changes) -> str:
        form = {
            "plan_id": BIG, "way": "difference", "payment": "wallet", "amount_difference": 300,
            "request_key": secrets.token_hex(16), "reason": "درخواست مشتری", **changes,
        }
        return unquote((await self.client.post(PAGE, data=form)).headers["location"])


class WebTests(WebCase):
    async def test_the_page_shows_every_plan_and_a_form_changes_it_once(self) -> None:
        self.assertEqual(set(self.asked), {"customer_services"})
        page = await self.client.get(PAGE)
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'id="modal-package-{BIG}"', page.text)
        self.assertIn('name="amount_difference" value="300"', page.text)
        key = secrets.token_hex(16)
        self.assertIn("/users?edit=1&ok=", await self.send(request_key=key))
        self.assertIn(ALREADY_DONE, await self.send(request_key=key))
        self.assertEqual((await self.wallet(), await self.plan_id()), (700, BIG))

    async def test_a_plan_name_is_escaped(self) -> None:
        self.plan.name = "<img src=x>"
        await self.session.commit()
        self.assertNotIn("<img src=x>", (await self.client.get(PAGE)).text)

    async def test_a_broken_form_a_missing_reason_and_an_old_price_change_nothing(self) -> None:
        for changes in ({"way": "x"}, {"plan_id": "99999999999"}, {"amount_difference": "-1"}, {"amount_difference": "nan"}):
            with self.subTest(changes=changes):
                self.assertIn(BAD_FORM, await self.send(**changes))
        for changes in ({"reason": ""}, {"amount_difference": 299}, {"payment": "gift"}):
            with self.subTest(changes=changes):
                self.assertIn("err=", await self.send(**changes))
        self.assertEqual((await self.wallet(), await self.plan_id(), await self.orders()), (1000, 1, []))

    async def test_another_shop_sees_and_changes_nothing(self) -> None:
        self.staff = SHOP_STAFF
        page = await self.client.get(PAGE)
        self.assertTrue(unquote(page.headers["location"]).startswith("/users?err="))
        self.assertTrue((await self.send()).startswith("/users?err="))
        self.assertEqual((await self.wallet(), await self.plan_id()), (1000, 1))

    async def test_an_empty_list_says_why_and_opens_the_setting(self) -> None:
        await leave_alone(self)
        page = (await self.client.get(PAGE)).text
        self.assertIn(CATEGORY_CLOSED.text, page)
        self.assertIn(f'href="{SETTING_PAGE}"', page)


class BotTests(StaffChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.data: dict = {}
        self.reason: str | None = None
        self.admin = BotUser(id=900, telegram_id=900, role="admin", referral_code="adm")
        stack = ExitStack()
        self.addCleanup(stack.close)
        bridge = SimpleNamespace(staff=OWNER)
        stack.enter_context(patch.object(bot, "resolve_bot_principal_bridge", AsyncMock(return_value=bridge)))
        stack.enter_context(patch.object(bot, "is_platform_admin", side_effect=lambda user: user.role == "admin"))
        stack.enter_context(patch.object(bot, "take_reason", AsyncMock(side_effect=self._take_reason)))
        self.ask = stack.enter_context(patch.object(bot, "ask_reason", AsyncMock()))
        self.shown = stack.enter_context(patch.object(bot, "safe_edit_text", AsyncMock()))

    async def _take_reason(self, *_args) -> str | None:
        reason, self.reason = self.reason, None
        return reason

    async def tap(self, data: str, *, user: BotUser | None = None) -> str | None:
        """Tap a button; the alert it answered with, if any."""
        async def update(**values) -> None:
            self.data.update(values)

        self.shown.reset_mock()
        callback = SimpleNamespace(data=data, message=SimpleNamespace(), answer=AsyncMock())
        state = SimpleNamespace(update_data=update, get_data=AsyncMock(side_effect=lambda: dict(self.data)))
        await bot.open_or_apply(callback, session=self.session, db_user=user or self.admin, state=state)
        call = callback.answer.await_args
        return call.args[0] if call and call.args else None

    def buttons(self) -> list[str]:
        rows = self.shown.await_args.kwargs["reply_markup"].inline_keyboard
        return [button.callback_data for row in rows for button in row]

    async def test_from_the_list_to_one_change(self) -> None:
        data = "spc:a:l:1:1"
        for wanted in (f"spc:a:p:1:1:{BIG}", f"spc:a:w:1:1:{BIG}:d", f"spc:a:g:1:1:{BIG}:d:w:300"):
            self.assertIsNone(await self.tap(data))
            self.assertIn(wanted, self.buttons())
            data = wanted
        await self.tap(data)
        self.ask.assert_awaited_once()
        self.assertEqual(await self.wallet(), 1000, "nothing happens before the reason")
        for _ in range(2):
            self.reason = "درخواست مشتری"
            self.assertIsNone(await self.tap(data))
        self.assertEqual((await self.wallet(), await self.plan_id()), (700, BIG))

    async def test_an_empty_list_says_why_and_opens_the_setting(self) -> None:
        await leave_alone(self)
        await self.tap("spc:a:l:1:1")
        self.assertIn(CATEGORY_CLOSED.text, self.shown.await_args.args[1])
        self.assertIn(bot.FIX_SCREENS[("a", "setting")], self.buttons())

    def test_staff_without_the_permission_get_no_button(self) -> None:
        desk = SimpleNamespace(office="s", may_open=frozenset({"plans"}))
        self.assertEqual(bot._fix_row(desk, CATEGORY_CLOSED), [])
        self.assertEqual(bot._fix_row(desk, ONLY_PLAN)[0][0].callback_data, "res:plans")

    def test_the_setting_is_on_the_screen_its_button_opens(self) -> None:
        for sections, office in ((OWNER_SECTIONS, "a"), (SHOP_SECTIONS, "s")):
            section, name = bot.FIX_SCREENS[(office, "setting")].split(":")[3:]
            fields = next(sub[2] for sub in sections[section]["subs"] if sub[0] == name)
            self.assertIn(CATEGORY_OPEN, [field[0] for field in fields])

    async def test_the_longest_button_fits_telegram(self) -> None:
        big = 2**31 - 1
        desk = bot.Desk("a", OWNER, None, SimpleNamespace(id=big), SimpleNamespace(id=big))
        data = desk.data("g", big, "d", "w", big)
        self.assertLessEqual(len(data.encode()), 64)
        self.assertIsNotNone(bot.SCREEN.match(data))

    async def test_a_forged_price_changes_nothing(self) -> None:
        data = f"spc:a:g:1:1:{BIG}:d:w:1"
        await self.tap(data)
        self.reason = "درخواست مشتری"
        self.assertTrue(await self.tap(data))
        self.assertEqual((await self.wallet(), await self.plan_id()), (1000, 1))

    async def test_a_customer_and_another_shop_are_refused(self) -> None:
        for office in "as":
            for data in (f"spc:{office}:l:1:1", f"spc:{office}:g:1:1:{BIG}:d:z:300"):
                with self.subTest(data=data):
                    self.reason, self.data = "درخواست مشتری", {bot.KEY_SLOT: secrets.token_hex(16)}
                    self.assertTrue(await self.tap(data, user=self.user))
                    self.shown.assert_not_awaited()
        self.assertEqual(await self.plan_id(), 1)
        with (
            patch.object(bot, "load_reseller_actor", AsyncMock(return_value=(77, SimpleNamespace()))),
            patch.object(bot, "has_bot_perm", return_value=True),
        ):
            self.assertTrue(await self.tap("spc:s:l:1:1", user=self.user))
            self.shown.assert_not_awaited()


class MiniAppTests(StaffChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        app = FastAPI()

        async def get_db():
            yield self.session

        register_miniapp_staff_plans(app, get_db=get_db)
        self.shop_id: int | None = None
        for target, mock in (
            ("app.api.miniapp_staff_plans.staff_member", AsyncMock(side_effect=self._member)),
            ("app.services.miniapp_customer_services.panel_staff", AsyncMock(return_value=OWNER)),
        ):
            one = patch(target, mock)
            one.start()
            self.addCleanup(one.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def _member(self, *_args, **_kwargs) -> SimpleNamespace:
        return SimpleNamespace(
            shop_id=self.shop_id, require=lambda _permission: None, is_admin=True,
            authz=authz_from_shop_perm_list([], role="admin"),
        )

    async def post(self, **changes) -> httpx.Response:
        body = {
            "plan_id": BIG, "way": "difference", "payment": "wallet", "amount": 300, "reason": "درخواست مشتری",
            "key": secrets.token_hex(16), **changes,
        }
        return await self.client.post("/api/mini/staff/services/1/plan", json=body)

    async def test_the_window_lists_the_plans_and_changes_once(self) -> None:
        data = (await self.client.get("/api/mini/staff/services/1/plans")).json()
        self.assertEqual(data["wallet"], 1000)
        cheap = next(one for one in data["plans"] if one["id"] == CHEAP)
        self.assertEqual([(way["way"], way["amount"]) for way in cheap["ways"]], [("renew", 150)])
        key = secrets.token_hex(16)
        self.assertEqual([(await self.post(key=key)).json()["changed"] for _ in range(2)], [True, False])
        self.assertEqual((await self.wallet(), await self.plan_id()), (700, BIG))

    async def test_an_empty_list_comes_with_its_reason_and_link(self) -> None:
        url = "/api/mini/staff/services/1/plans"
        self.assertIsNone((await self.client.get(url)).json()["nothing"])
        await leave_alone(self)
        self.assertEqual((await self.client.get(url)).json()["nothing"], {
            "text": CATEGORY_CLOSED.text, "hint": CATEGORY_CLOSED.hint, "fix": "setting",
            "label": CATEGORY_CLOSED.fix_label, "path": SETTING_PAGE,
        })

    async def test_a_bad_body_and_another_shop_change_nothing(self) -> None:
        for changes in ({"amount": True}, {"amount": -1}, {"plan_id": 2**31}, {"extra": 1}):
            with self.subTest(changes=changes):
                self.assertEqual((await self.post(**changes)).status_code, 422)
        for changes in ({"amount": 299}, {"reason": ""}, {"key": "short"}):
            with self.subTest(changes=changes):
                self.assertEqual((await self.post(**changes)).status_code, 400)
        self.shop_id = 77
        self.assertEqual((await self.client.get("/api/mini/staff/services/1/plans")).status_code, 404)
        self.assertEqual((await self.post()).status_code, 404)
        self.assertEqual((await self.wallet(), await self.plan_id()), (1000, 1))
