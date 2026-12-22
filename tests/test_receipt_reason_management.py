"""Managing the rejection reasons on the web page and in the bot: whose reasons, refusals, escaping."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException

from app.api.receipt_reason_pages import PAGE, register_receipt_reason_pages
from app.bot.handlers import receipt_reason_editor as editor
from app.services.authz import authz_from_staff, can_shop
from app.services.customer_trust import score_explainer
from app.services.receipt_reject_reasons import RejectReason, list_reasons
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP, OTHER = 41, 42
OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active"}
SHOP_STAFF = {"role": "reseller", "permissions": ["shop_settings"], "bot_user_id": SHOP}
NO_PERMISSION = {"role": "reseller", "permissions": ["payments"], "bot_user_id": SHOP}
BARE_ADMIN = {"role": "admin", "permissions": []}
HOSTILE = "<script>alert(1)</script>"


def _render(request, name, ctx, status_code=200):
    from app.api.app import render

    return render(request, name, ctx, status_code=status_code)


class ManagementCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER)

    async def reasons(self, shop: int | None) -> list[RejectReason]:
        async with self.Session() as session:
            return await list_reasons(session, shop, include_disabled=True)

    async def own(self, shop: int | None) -> list[RejectReason]:
        return [reason for reason in await self.reasons(shop) if not reason.is_system]


class ReasonPageTests(ManagementCase):
    async def call(self, staff: dict, method: str, path: str = "", **form: str) -> httpx.Response:
        app = FastAPI()

        async def db():
            async with self.Session() as session:
                yield session

        def require_perm(perm: str):
            async def guard():
                if not can_shop(authz_from_staff(staff), perm):
                    raise HTTPException(status_code=403)
                return staff

            return guard

        register_receipt_reason_pages(app, render=_render, require_perm=require_perm, get_db=db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, PAGE + path, data=form or None, follow_redirects=False)

    async def test_only_staff_who_manage_the_shops_settings_open_it(self) -> None:
        self.assertEqual((await self.call(OWNER, "GET")).status_code, 200)
        page = await self.call(SHOP_STAFF, "GET")
        self.assertEqual(page.status_code, 200)
        self.assertTrue(all(paragraph in page.text for paragraph in score_explainer()))
        for staff in (NO_PERMISSION, BARE_ADMIN):
            self.assertEqual((await self.call(staff, "GET")).status_code, 403)
            self.assertEqual((await self.call(staff, "POST", "/new", title="a", customer_text="b")).status_code, 403)
        self.assertEqual(await self.own(None), [])

    async def test_a_reason_is_added_to_the_staffs_own_shop_and_escaped(self) -> None:
        response = await self.call(SHOP_STAFF, "POST", "/new", title=HOSTILE, customer_text=HOSTILE, is_enabled="1")
        self.assertEqual(response.headers["location"], f"{PAGE}?ok=created")
        self.assertEqual(len(await self.own(SHOP)), 1)
        self.assertEqual((await self.own(OTHER), await self.own(None)), ([], []))
        page = (await self.call(SHOP_STAFF, "GET")).text
        self.assertNotIn(HOSTILE, page)
        self.assertIn("&lt;script&gt;", page)

    async def test_another_shops_reason_cannot_be_changed_or_removed(self) -> None:
        await self.call(OWNER, "POST", "/new", title="پلتفرم", customer_text="متن", is_enabled="1")
        ref = (await self.own(None))[0].ref
        for path in (f"/{ref}", f"/{ref}/hide", f"/{ref}/remove"):
            with self.subTest(path=path):
                self.assertEqual((await self.call(SHOP_STAFF, "POST", path, title="x", customer_text="y")).status_code, 400)
        kept = (await self.own(None))[0]
        self.assertEqual((kept.title, kept.is_enabled), ("پلتفرم", True))

    async def test_a_refused_form_comes_back_with_what_was_typed(self) -> None:
        response = await self.call(SHOP_STAFF, "POST", "/new", title="عنوان من", customer_text=" ")
        self.assertEqual(response.status_code, 400)
        self.assertIn('value="عنوان من"', response.text)
        self.assertEqual(await self.own(SHOP), [])

    async def test_saving_a_built_in_reason_keeps_its_penalty(self) -> None:
        before = next(r for r in await self.reasons(SHOP) if r.code == "fake")
        await self.call(SHOP_STAFF, "POST", "/s.fake", customer_text="متن ما", is_enabled="1")
        after = next(r for r in await self.reasons(SHOP) if r.code == "fake")
        self.assertEqual((after.customer_text, after.penalty, after.duration_days), ("متن ما", before.penalty, before.duration_days))

    async def test_the_penalty_and_duration_are_saved_and_checked(self) -> None:
        await self.call(SHOP_STAFF, "POST", "/s.fake", customer_text="متن", is_enabled="1", penalty="۲۵", duration="0")
        saved = next(r for r in await self.reasons(SHOP) if r.code == "fake")
        self.assertEqual((saved.penalty, saved.duration_days), (25, None))
        for bad in ({"penalty": "51"}, {"penalty": "-1"}, {"penalty": "x"}, {"duration": "731"}, {"duration": "nan"}):
            with self.subTest(bad=bad):
                response = await self.call(SHOP_STAFF, "POST", "/s.fake", customer_text="متن", is_enabled="1", **bad)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(next(r for r in await self.reasons(SHOP) if r.code == "fake"), saved)


class ReasonEditorBotTests(ManagementCase):
    def setUp(self) -> None:
        super().setUp()
        self.data: dict = {}
        self.state = SimpleNamespace(
            get_data=AsyncMock(side_effect=lambda: dict(self.data)), get_state=AsyncMock(side_effect=lambda: self.step),
            update_data=AsyncMock(side_effect=lambda values: self.data.update(values)), set_state=AsyncMock(),
        )
        self.step: str | None = None
        self.finish, self.ask, self.edit = AsyncMock(), AsyncMock(), AsyncMock()
        for name, fake in (
            ("finish_text_step", self.finish), ("ask_text", self.ask), ("safe_edit_text", self.edit),
            ("delete_user_message", AsyncMock()),
        ):
            target = patch.object(editor, name, fake)
            target.start()
            self.addCleanup(target.stop)

    async def tap(self, data: str, shop: int | None) -> AsyncMock:
        callback = AsyncMock()
        callback.data = data
        with patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=shop)):
            async with self.Session() as session:
                await editor.shop_reasons(callback, session, SimpleNamespace(id=1), self.state)
        return callback

    async def type(self, text: str, step: str) -> AsyncMock:
        self.step = f"ShopReasonInput:{step}"
        message = AsyncMock()
        message.text = text
        with patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=SHOP)):
            async with self.Session() as session:
                await editor.shop_reason_input(message, session, SimpleNamespace(id=1), self.state)
        return message

    async def test_the_list_says_how_the_score_is_made(self) -> None:
        await self.tap("rjr:r:l", SHOP)
        shown = next(arg for arg in self.edit.await_args.args if isinstance(arg, str))
        self.assertTrue(all(paragraph in shown for paragraph in score_explainer()))

    async def test_a_new_reason_takes_a_title_then_a_text(self) -> None:
        await self.tap("rjr:r:n", SHOP)
        await self.type("کارت دیگری", "title")
        self.assertEqual(await self.own(SHOP), [])
        await self.type("با کارت خودتان واریز کنید", "text")
        own = await self.own(SHOP)
        self.assertEqual([(r.title, r.customer_text) for r in own], [("کارت دیگری", "با کارت خودتان واریز کنید")])
        self.assertEqual(await self.own(None), [])

    async def test_someone_without_shop_settings_changes_nothing(self) -> None:
        callback = await self.tap("rjr:r:e:s.fake", None)
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.assertTrue(all(reason.is_enabled for reason in await self.reasons(SHOP)))

    async def test_one_tap_hides_a_reason_for_that_shop(self) -> None:
        await self.tap("rjr:r:e:s.fake", SHOP)
        hidden = [reason.code for reason in await self.reasons(SHOP) if not reason.is_enabled]
        self.assertEqual(hidden, ["fake"])
        self.assertTrue(all(reason.is_enabled for reason in await self.reasons(OTHER)))

    async def test_penalty_and_duration_are_one_tap(self) -> None:
        await self.tap("rjr:r:p:s.fake", SHOP)
        offered = [b.callback_data for row in self.edit.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertIn("rjr:r:P:s.fake:50", offered)
        self.assertTrue(all(len(data.encode()) <= 64 for data in offered))
        await self.tap("rjr:r:P:s.fake:50", SHOP)
        await self.tap("rjr:r:D:s.fake:0", SHOP)
        await self.tap("rjr:r:P:s.fake:900", SHOP)
        await self.tap("rjr:r:P:s.fake:x", SHOP)
        fake = next(r for r in await self.reasons(SHOP) if r.code == "fake")
        self.assertEqual((fake.penalty, fake.duration_days), (50, None))

    async def test_a_refused_text_keeps_the_prompt_open(self) -> None:
        await self.tap("rjr:r:t:s.fake", SHOP)
        message = await self.type("x" * 301, "text")
        message.answer.assert_awaited_once()
        self.finish.assert_not_awaited()
