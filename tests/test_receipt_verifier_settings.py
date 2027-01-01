"""The external receipt verifier's settings in the panel and the bot: owner only, per shop, token hidden, safe address."""

from __future__ import annotations

import importlib.util
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, HTTPException
from sqlalchemy import inspect, select, text

from app.api import receipt_verifier_pages as pages
from app.api.receipt_verifier_pages import PAGE, register_receipt_verifier_pages
from app.bot.handlers import receipt_verifier_bot as screen
from app.bot.payment_list_entries import sub_entry_callback
from app.db.models import BotUser, ReceiptVerifier, ResellerProfile
from app.services import receipt_verifier as verifier
from app.services import receipt_verifier_config as config
from app.services.platform_identity import is_explicit_owner_staff
from app.services.receipt_verifier_config import Outcome, VerifierConfigError, VerifierDraft
from app.services.url_safety import UnsafeUrlError
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine

SHOP, OTHER = 41, 42
URL, TOKEN = "https://verifier.example.com/receipts", "t0k3n-" + "a" * 40
SERVER = {"RECEIPT_VERIFIER_MAIN_URL": "https://server.example.com/r", "RECEIPT_VERIFIER_MAIN_TOKEN": "s" * 40}
OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active"}
HOSTILE = "<script>alert(1)</script>"


class SettingsCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER)
        async with self.Session() as session:
            session.add_all([ResellerProfile(user_id=shop, is_active=True) for shop in (SHOP, OTHER)])
            await session.commit()

    async def add(self, shop: int | None, *, is_enabled: bool = True) -> None:
        async with self.Session() as session:
            await config.add_verifier(session, shop, VerifierDraft(URL, TOKEN, is_enabled))
            await session.commit()

    async def saved(self) -> dict[int | None, ReceiptVerifier]:
        async with self.Session() as session:
            return {row.shop_id: row for row in await session.scalars(select(ReceiptVerifier))}

    async def route(self, shop: int | None) -> config.Route | None:
        async with self.Session() as session:
            return await config.route_of(session, shop)


class RouteTests(SettingsCase):
    async def test_a_service_serves_only_its_own_shop(self) -> None:
        await self.add(SHOP)
        self.assertEqual((await self.route(SHOP)).endpoint, config.Endpoint(URL, TOKEN, True))
        self.assertIsNone(await self.route(OTHER))
        self.assertIsNone(await self.route(None))

    @patch.dict(os.environ, SERVER)
    async def test_the_saved_service_wins_over_the_servers_variables_even_switched_off(self) -> None:
        self.assertEqual((await self.route(None)).endpoint.url, SERVER["RECEIPT_VERIFIER_MAIN_URL"])
        await self.add(None, is_enabled=False)
        self.assertIsNone(await self.route(None))
        async with self.Session() as session:
            self.assertEqual(await config.server_shop_labels(session), [])
            await config.remove_verifier(session, None)
            self.assertEqual(await config.server_shop_labels(session), [config.MAIN_LABEL])
            await session.commit()
        self.assertEqual((await self.route(None)).endpoint.url, SERVER["RECEIPT_VERIFIER_MAIN_URL"])

    async def test_switching_off_sends_new_orders_the_usual_way(self) -> None:
        await self.add(SHOP)
        async with self.Session() as session:
            self.assertTrue(await verifier.destination_for_verifier(session, SHOP, "1" * 16))
            await config.toggle_verifier(session, SHOP, is_enabled=False)
            self.assertIsNone(await verifier.destination_for_verifier(session, SHOP, "1" * 16))

    async def test_unsafe_addresses_and_weak_tokens_are_refused(self) -> None:
        bad = [
            ("http://verifier.example.com", TOKEN), ("https://127.0.0.1/x", TOKEN), ("https://10.0.0.5/x", TOKEN),
            ("https://localhost/x", TOKEN), ("https://verifier.example.com:8443/x", TOKEN), ("https://u:p@example.com/x", TOKEN),
            (URL + "?key=1", TOKEN), (URL + "#x", TOKEN), (URL, "short"), (URL, "رمز" * 20), (URL, "a b" * 20), (URL, ""),
        ]
        for url, token in bad:
            with self.subTest(url=url, token=token):
                async with self.Session() as session:
                    with self.assertRaises(VerifierConfigError):
                        await config.add_verifier(session, None, VerifierDraft(url, token, True))
        self.assertEqual(await self.saved(), {})

    async def test_a_saved_token_never_goes_to_another_host(self) -> None:
        await self.add(SHOP)
        async with self.Session() as session:
            with self.assertRaises(VerifierConfigError):
                await config.update_verifier(session, SHOP, VerifierDraft("https://other.example.com/r", "", True))
            await config.update_verifier(session, SHOP, VerifierDraft(URL + "/v2", "", True))
            await session.commit()
        self.assertEqual((await self.route(SHOP)).endpoint, config.Endpoint(URL + "/v2", TOKEN, True))

    async def test_only_real_active_shops_once_each(self) -> None:
        await self.add(SHOP)
        async with self.Session() as session:
            for shop in (SHOP, 999):
                with self.assertRaises(VerifierConfigError):
                    await config.add_verifier(session, shop, VerifierDraft(URL, TOKEN, True))
            self.assertEqual([key for key, _label in await config.open_shops(session)], ["main", str(OTHER)])
        for key in ("", "0", "-1", "41x", "٤١", "9" * 12):
            with self.assertRaises(VerifierConfigError):
                config.shop_of_key(key)


class ConnectionTests(SettingsCase):
    async def check(self, respond, *, resolve: AsyncMock | None = None) -> Outcome:
        client = httpx.AsyncClient
        with (
            patch.object(verifier, "ensure_host_resolves_public", resolve or AsyncMock()),
            patch.object(verifier.httpx, "AsyncClient", lambda **_kw: client(transport=httpx.MockTransport(respond))),
        ):
            async with self.Session() as session:
                return await verifier.check_connection(session, SHOP)

    async def test_each_answer_is_named_and_kept(self) -> None:
        await self.add(SHOP, is_enabled=False)
        sent: list[dict] = []

        def good(request: httpx.Request) -> httpx.Response:
            sent.append(json.loads(request.content))
            reply = json.dumps({"receipt_id": sent[-1]["receipt_id"], "decision": "review"}).encode()
            return httpx.Response(200, stream=httpx.ByteStream(reply))

        def refuse(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route")

        cases = [
            (good, Outcome.OK), (lambda _r: httpx.Response(401), Outcome.DENIED), (refuse, Outcome.UNREACHABLE),
            (lambda _r: httpx.Response(500), Outcome.HTTP_ERROR), (lambda _r: httpx.Response(302), Outcome.HTTP_ERROR),
            (lambda _r: httpx.Response(200, stream=httpx.ByteStream(b"<html>")), Outcome.BAD_REPLY),
        ]
        for respond, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(await self.check(respond), expected)
                self.assertEqual((await self.saved())[SHOP].last_outcome, expected.value)
        self.assertEqual((sent[0]["payment_id"], sent[0]["destination_card"]), (0, "0" * 16))

    async def test_a_name_that_points_inside_is_never_called(self) -> None:
        await self.add(SHOP)
        called: list[httpx.Request] = []
        outcome = await self.check(called.append, resolve=AsyncMock(side_effect=UnsafeUrlError("private")))
        self.assertEqual((outcome, called), (Outcome.UNREACHABLE, []))


class PageTests(SettingsCase):
    async def call(self, method: str, path: str = "", *, staff: dict = OWNER, **form: str) -> httpx.Response:
        from app.api.app import render

        async def db():
            async with self.Session() as session:
                yield session

        async def require_admin() -> dict:
            if staff.get("role") != "admin" or not is_explicit_owner_staff(staff):
                raise HTTPException(status_code=403)
            return staff

        app = FastAPI()
        register_receipt_verifier_pages(app, render=render, require_admin=require_admin, get_db=db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, PAGE + path, data=form or None, follow_redirects=False)

    async def test_only_the_platform_owner_opens_or_changes_it(self) -> None:
        await self.add(SHOP)
        shop_staff = {"role": "reseller", "permissions": ["shop_settings", "payments"], "bot_user_id": SHOP}
        for staff in (shop_staff, {"role": "admin", "permissions": []}):
            self.assertEqual((await self.call("GET", staff=staff)).status_code, 403)
            for path in ("/new", f"/{SHOP}", f"/{SHOP}/off", f"/{SHOP}/test", f"/{SHOP}/remove"):
                self.assertEqual((await self.call("POST", path, staff=staff, url=URL, token=TOKEN)).status_code, 403)
        self.assertTrue((await self.saved())[SHOP].is_enabled)

    async def test_a_service_is_added_and_its_token_never_comes_back(self) -> None:
        reply = await self.call("POST", "/new", shop=str(SHOP), url=URL, token=TOKEN, is_enabled="1")
        self.assertEqual(reply.headers["location"], f"{PAGE}?ok=created")
        row = (await self.saved())[SHOP]
        self.assertNotIn(TOKEN, row.token_encrypted)
        page = (await self.call("GET")).text
        self.assertIn(URL, page)
        self.assertNotIn(TOKEN, page)
        self.assertNotIn(row.token_encrypted, page)

    async def test_a_refused_save_reopens_the_window_without_the_token(self) -> None:
        reply = await self.call("POST", "/new", shop="main", url="https://127.0.0.1/" + HOSTILE, token=TOKEN)
        self.assertEqual(reply.status_code, 400)
        self.assertIn('class="ui-modal ds open" id="modal-verifier-new"', reply.text)
        self.assertNotIn(TOKEN, reply.text)
        self.assertNotIn(HOSTILE, reply.text)
        self.assertEqual(await self.saved(), {})

    async def test_row_actions_change_only_that_shop(self) -> None:
        await self.add(SHOP)
        await self.add(OTHER)
        self.assertEqual((await self.call("POST", f"/{SHOP}/off")).headers["location"], f"{PAGE}?ok=off")
        self.assertEqual((await self.call("POST", f"/{SHOP}/boom")).status_code, 400)
        rows = await self.saved()
        self.assertEqual((rows[SHOP].is_enabled, rows[OTHER].is_enabled), (False, True))
        await self.call("POST", f"/{SHOP}/remove")
        self.assertEqual(set(await self.saved()), {OTHER})

    async def test_a_failed_test_says_why_and_a_shops_name_is_escaped(self) -> None:
        await self.add(SHOP)
        async with self.Session() as session:
            (await session.get(BotUser, SHOP)).full_name = HOSTILE
            await session.commit()
        self.assertNotIn(HOSTILE, (await self.call("GET")).text)
        with patch.object(pages, "check_connection", AsyncMock(return_value=Outcome.DENIED)):
            reply = await self.call("POST", f"/{SHOP}/test")
        self.assertEqual(reply.headers["location"], f"{PAGE}?test=denied")
        self.assertIn("رمز را نپذیرفت", (await self.call("GET", "?test=denied")).text)


class BotScreenTests(SettingsCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.data: dict = {}
        self.step: str | None = None
        self.state = SimpleNamespace(
            get_data=AsyncMock(side_effect=lambda: dict(self.data)), get_state=AsyncMock(side_effect=lambda: self.step),
            update_data=AsyncMock(side_effect=lambda values: self.data.update(values)), set_state=AsyncMock(),
        )
        self.finish, self.ask, self.edit, self.delete = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        for name, fake in (
            ("finish_text_step", self.finish), ("ask_text", self.ask), ("safe_edit_text", self.edit),
            ("delete_user_message", self.delete),
        ):
            target = patch.object(screen, name, fake)
            target.start()
            self.addCleanup(target.stop)

    async def tap(self, data: str) -> AsyncMock:
        callback = AsyncMock()
        callback.data = data
        async with self.Session() as session:
            await screen.verifier_callback(callback, session, self.state)
        return callback

    async def type(self, text_: str, step) -> AsyncMock:
        self.step = step.state
        message = AsyncMock()
        message.text = text_
        async with self.Session() as session:
            await screen.verifier_input(message, session, self.state)
        return message

    async def test_a_new_service_starts_switched_off_and_its_token_is_deleted_and_not_shown(self) -> None:
        await self.tap(f"rvf:a:{SHOP}")
        await self.type(URL, screen.VerifierInput.url)
        self.assertEqual(self.ask.await_args.kwargs["quick"], ())
        self.delete.reset_mock()
        await self.type(TOKEN, screen.VerifierInput.token)
        self.delete.assert_awaited_once()
        self.assertNotIn(TOKEN, self.finish.await_args.kwargs["text"] + str(self.data))
        row = (await self.saved())[SHOP]
        self.assertEqual((row.url, row.is_enabled), (URL, False))
        await self.tap(f"rvf:o:{SHOP}")
        self.assertEqual((await self.route(SHOP)).endpoint.token, TOKEN)

    async def test_the_old_token_is_offered_only_for_the_same_host(self) -> None:
        await self.add(SHOP)
        await self.tap(f"rvf:u:{SHOP}")
        await self.type("https://other.example.com/r", screen.VerifierInput.url)
        self.assertEqual(self.ask.await_args.kwargs["quick"], ())
        await self.type(screen._SAME_TOKEN, screen.VerifierInput.token)
        self.finish.assert_not_awaited()
        await self.type(URL + "/v2", screen.VerifierInput.url)
        self.assertEqual(len(self.ask.await_args.kwargs["quick"]), 1)
        await self.type(screen._SAME_TOKEN, screen.VerifierInput.token)
        self.assertEqual((await self.route(SHOP)).endpoint, config.Endpoint(URL + "/v2", TOKEN, True))

    async def test_list_test_remove_and_forged_callbacks(self) -> None:
        await self.add(SHOP)
        await self.tap("rvf:l")
        buttons = [b.callback_data for row in self.edit.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertEqual(buttons[:2], [f"rvf:g:{SHOP}", "rvf:n"])
        with patch.object(screen, "check_connection", AsyncMock(return_value=Outcome.BAD_REPLY)):
            await self.tap(f"rvf:t:{SHOP}")
        self.assertIn("طبق قرارداد نیست", self.edit.await_args.args[1])
        for data in ("rvf:o:999", "rvf:g:x", "rvf:zz"):
            self.assertTrue((await self.tap(data)).answer.await_args.kwargs["show_alert"])
        await self.tap(f"rvf:X:{SHOP}")
        self.assertEqual(await self.saved(), {})

    async def test_only_the_owners_payment_settings_lead_to_it_and_back(self) -> None:
        from app.bot.handlers import admin_settings, reseller_settings

        subs = [sub[0] for sub in admin_settings.SECTIONS["pay"]["subs"]]
        self.assertEqual(subs[subs.index("card_auto") + 1], "verifier")
        self.assertEqual(sub_entry_callback("adm", "pay", "verifier"), "rvf:l")
        self.assertNotIn("verifier", [sub[0] for sub in reseller_settings.SECTIONS["pay"]["subs"]])
        await self.tap("rvf:l")
        back = self.edit.await_args.kwargs["reply_markup"].inline_keyboard[-1][0].callback_data
        callback = AsyncMock()
        async with self.Session() as session:
            await admin_settings._render_section(callback, session, back.rsplit(":", 1)[-1])
        shown = callback.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertIn("rvf:l", [button.callback_data for row in shown for button in row])


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_the_other_rows(self) -> None:
        path = Path(__file__).parents[1] / "alembic/versions/0225_receipt_verifier_settings.py"
        spec = importlib.util.spec_from_file_location("migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO bot_users VALUES (1)"))
            migration.upgrade()
            conn.execute(text("INSERT INTO receipt_verifiers (shop_id, url, token_encrypted) VALUES (1, 'u', 't')"))
            migration.upgrade()
            self.assertIs(conn.scalar(text("SELECT is_enabled FROM receipt_verifiers")), False)
            migration.downgrade()
            self.assertEqual(inspect(conn).get_table_names(), ["bot_users"])
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM bot_users")), 1)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
