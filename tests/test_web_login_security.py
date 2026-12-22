"""Second login step, recorded sessions, signing out, and refusing half-set-up accounts."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("WEB_SECRET", "x" * 48)

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.api import app as app_module
from app.api import login_pages
from app.db.models import ResellerProfile, WebAccountSecurity, WebSession
from app.services import two_factor, web_sessions
from tests.postgres_support import scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

SHOP = "reseller:5"


def code_at(secret: str, *, steps: int = 0) -> str:
    return two_factor.totp_code(secret, int(time.time() // two_factor.STEP_SECONDS) + steps)


class TotpTests(unittest.TestCase):
    def test_codes_match_the_published_vectors(self) -> None:
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # RFC 6238, appendix B (last six digits)
        for moment, code in ((59, "287082"), (1111111109, "081804"), (20000000000, "353130")):
            self.assertEqual(two_factor.totp_code(secret, moment // 30), code)


class _Case(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = app_module.SessionLocal
        self.addCleanup(patch.stopall)
        self.failures: list[str] = []
        for module in ("app.api.web_login", "app.api.account_security_pages"):
            patch(f"{module}.login_fail", self.failures.append).start()
            patch(f"{module}.login_success", lambda key: None).start()
            patch(f"{module}.login_blocked", lambda key: self.failures.count(key) >= 8).start()

    async def enable(self, account: str) -> tuple[str, list[str]]:
        async with self.Session() as session:
            secret = await two_factor.begin_setup(session, account)
            codes = await two_factor.finish_setup(session, account, code_at(secret, steps=-1))
        return secret, codes

    async def accept(self, account: str, code: str) -> bool:
        async with self.Session() as session:
            return await two_factor.accept_code(session, account, code)

    async def sign_in(self, payload: dict, agent: str = "Chrome/1 Android") -> dict:
        async with self.Session() as session:
            return await web_sessions.open_session(session, payload, ip="1.2.3.4", user_agent=agent)


class TwoFactorTests(_Case):
    async def test_a_code_works_once_even_for_two_requests_at_the_same_time(self) -> None:
        secret, _ = await self.enable(SHOP)
        code = code_at(secret)
        self.assertEqual(sorted(await asyncio.gather(*(self.accept(SHOP, code) for _ in range(4)))),
                         [False, False, False, True])

    async def test_a_recovery_code_works_once_and_persian_digits_are_read(self) -> None:
        secret, codes = await self.enable(SHOP)
        self.assertTrue(await self.accept(SHOP, codes[0].upper()))
        self.assertFalse(await self.accept(SHOP, codes[0]))
        self.assertTrue(await self.accept(SHOP, code_at(secret).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))))

    async def test_a_wrong_or_old_code_or_another_account_is_refused(self) -> None:
        secret, codes = await self.enable(SHOP)
        for account, code in ((SHOP, ""), (SHOP, code_at(secret, steps=-5)), ("admin", code_at(secret)), ("admin", codes[0])):
            self.assertFalse(await self.accept(account, code), (account, code))

    async def test_an_unconfirmed_setup_changes_nothing(self) -> None:
        async with self.Session() as session:
            await two_factor.begin_setup(session, SHOP)
            self.assertFalse(await two_factor.is_enabled(session, SHOP))
            with self.assertRaises(ValueError):
                await two_factor.finish_setup(session, SHOP, "000000x")
            self.assertFalse(await two_factor.is_enabled(session, SHOP))

    async def test_a_new_setup_cannot_replace_a_step_that_is_on(self) -> None:
        secret, _ = await self.enable(SHOP)
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await two_factor.begin_setup(session, SHOP)
        self.assertTrue(await self.accept(SHOP, code_at(secret)))

    async def test_the_secret_and_codes_are_not_stored_readable(self) -> None:
        secret, codes = await self.enable(SHOP)
        async with self.Session() as session:
            row = await session.get(WebAccountSecurity, SHOP)
        self.assertNotIn(secret, row.totp_secret)
        self.assertNotIn(codes[0].replace("-", ""), row.recovery_hashes)


class LoginFlowTests(_Case):
    async def login(self) -> object:
        def verify(user: str, password: str) -> bool:
            return (user, password) == ("admin", "right-password")

        with patch.object(login_pages, "verify_web_admin", verify), patch.object(
            login_pages, "load_web_admin", lambda: {"username": "admin", "password": "h", "token": "t"}
        ), patch.object(login_pages, "_login_blocked", lambda key: False):
            return await self.client.post(
                "/login", data={"username": "admin", "password": "right-password"}, headers={"origin": "http://panel.test"}
            )

    async def enter(self, code: str) -> object:
        return await self.client.post("/login/code", data={"code": code}, headers={"origin": "http://panel.test"})

    async def test_without_the_second_step_the_password_opens_a_recorded_session(self) -> None:
        response = await self.login()
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].endswith("/home"))
        payload = self.signer.loads(self.client.cookies["session"])
        async with self.Session() as session:
            self.assertEqual((await session.get(WebSession, payload["sid"])).account, "admin")

    async def test_with_the_second_step_the_password_alone_opens_nothing(self) -> None:
        secret, _ = await self.enable("admin")
        response = await self.login()
        self.assertEqual(response.headers["location"], "/login/code")
        self.assertNotIn("session", self.client.cookies)
        # The held login is not a session, even under the session's name.
        held = self.client.cookies["login_step"]
        refused = await self.client.get("/security", headers={"cookie": f"session={held}"})
        self.assertEqual(refused.status_code, 303)
        self.assertEqual((await self.enter("000 00x")).status_code, 400)
        self.assertNotIn("session", self.client.cookies)
        accepted = await self.enter(code_at(secret))
        self.assertTrue(accepted.headers["location"].endswith("/home"))
        self.assertIn("session", self.client.cookies)

    async def test_guessing_codes_locks_the_account(self) -> None:
        secret, _ = await self.enable("admin")
        await self.login()
        for _ in range(8):
            self.assertEqual((await self.enter("bad")).status_code, 400)
        self.assertEqual((await self.enter(code_at(secret))).status_code, 429)
        self.assertIn("code|admin", self.failures)

    async def test_the_code_page_needs_a_password_first(self) -> None:
        self.assertEqual((await self.client.get("/login/code")).headers["location"], "/login")
        self.assertEqual((await self.enter("123456")).status_code, 400)


class SessionTests(_Case):
    async def test_the_owner_turns_the_step_on_from_the_page(self) -> None:
        payload = await self.sign_in(OWNER_SESSION)
        with patch("app.api.account_security_pages.current_password_matches", return_value=False):
            await self.call(payload, "POST", "/security/two-factor/start", data={"password": "no"})
        async with self.Session() as session:
            self.assertIsNone(await two_factor.pending_secret(session, "admin"))
        with patch("app.api.account_security_pages.current_password_matches", return_value=True):
            await self.call(payload, "POST", "/security/two-factor/start", data={"password": "yes"})
        page = await self.call(payload, "GET", "/security")
        self.assertIn("data:image/png;base64,", page.text)
        async with self.Session() as session:
            secret = await two_factor.pending_secret(session, "admin")
        done = await self.call(payload, "POST", "/security/two-factor/enable", data={"code": code_at(secret, steps=-1)})
        self.assertEqual(len(re.findall(r"<code>[a-z2-7]{5}-[a-z2-7]{5}</code>", done.text)), 8)
        await self.call(payload, "POST", "/security/two-factor/off", data={"code": "111"})
        async with self.Session() as session:
            self.assertTrue(await two_factor.is_enabled(session, "admin"))
        await self.call(payload, "POST", "/security/two-factor/off", data={"code": code_at(secret)})
        async with self.Session() as session:
            self.assertFalse(await two_factor.is_enabled(session, "admin"))

    async def test_an_ended_session_is_refused_and_the_others_stay(self) -> None:
        first, second = await self.sign_in(OWNER_SESSION), await self.sign_in(OWNER_SESSION, "Firefox/1 Windows")
        page = await self.call(first, "GET", "/security")
        self.assertIn("Firefox · Windows", page.text)
        await self.call(first, "POST", "/security/sessions/end", data={"sid": second["sid"]})
        self.assertEqual((await self.call(second, "GET", "/security")).status_code, 303)
        self.assertEqual((await self.call(first, "GET", "/security")).status_code, 200)

    async def test_another_account_cannot_end_or_see_a_session(self) -> None:
        owner, shop = await self.sign_in(OWNER_SESSION), await self.sign_in(SHOP_SESSION)
        async with self.Session() as session:
            self.assertFalse(await web_sessions.end_session(session, shop, owner["sid"]))
            self.assertEqual([row.sid for row in await web_sessions.list_sessions(session, shop)], [shop["sid"]])
            self.assertTrue(await web_sessions.session_counts(session, owner))

    async def test_signing_out_everywhere_also_ends_cookies_from_before_sessions_were_recorded(self) -> None:
        current, other = await self.sign_in(OWNER_SESSION), await self.sign_in(OWNER_SESSION)
        self.assertEqual((await self.call(OWNER_SESSION, "GET", "/security")).status_code, 200)
        response = await self.call(current, "POST", "/security/sessions/end-others")
        renewed = self.signer.loads(re.search(r"session=([^;]+)", response.headers["set-cookie"])[1])
        for payload in (OWNER_SESSION, other):
            self.assertEqual((await self.call(payload, "GET", "/security")).status_code, 303)
        self.assertEqual((await self.call(renewed, "GET", "/security")).status_code, 200)
        async with self.Session() as session:
            self.assertTrue(await web_sessions.session_counts(session, SHOP_SESSION))

    async def test_a_link_signs_nobody_out_and_the_button_ends_the_session(self) -> None:
        payload = await self.sign_in(OWNER_SESSION)
        page = await self.call(payload, "GET", "/logout")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("session=", page.headers.get("set-cookie", ""))
        self.assertIn('method="post" action="/logout"', page.text)
        await self.call(payload, "POST", "/logout")
        self.assertEqual((await self.call(payload, "GET", "/security")).status_code, 303)

    async def test_old_rows_are_removed_at_the_next_login(self) -> None:
        old = await self.sign_in(OWNER_SESSION)
        async with self.Session() as session:
            (await session.get(WebSession, old["sid"])).created_at = datetime.now(timezone.utc) - timedelta(days=8)
            await session.commit()
        new = await self.sign_in(OWNER_SESSION)
        async with self.Session() as session:
            self.assertEqual(list(await session.scalars(select(WebSession.sid))), [new["sid"]])

    async def test_a_shop_without_a_password_admits_no_session(self) -> None:
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile))
            profile.web_password_hash = None
            await session.commit()
        for payload in (SHOP_SESSION, {**SHOP_SESSION, "pv": ""}):
            self.assertEqual((await self.call(payload, "GET", "/security")).status_code, 303)


class RecoveryCommandTests(_Case):
    async def test_the_account_is_found_by_its_web_username(self) -> None:
        with patch.object(web_sessions, "load_web_admin", lambda: {"username": "Boss"}):
            async with self.Session() as session:
                found = [await web_sessions.account_by_username(session, name) for name in ("boss", "SHOP", "nobody")]
        self.assertEqual(found, ["admin", SHOP, None])


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0188_web_sessions.py"
        spec = importlib.util.spec_from_file_location("web_sessions_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
            present = [sa.inspect(conn).has_table(table) for table in ("web_sessions", "web_account_security")]
            migration.downgrade()
            present += [sa.inspect(conn).has_table(table) for table in ("web_sessions", "web_account_security")]
            migration.upgrade()
        self.assertEqual(present, [True, True, False, False])


if __name__ == "__main__":
    unittest.main()
