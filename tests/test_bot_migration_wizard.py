"""The wizard's migration page over HTTP: who may send a file, the whole path to a finished import, restarts."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from sqlalchemy import func, select

from app.api import setup_migration_pages
from app.api.app import create_api_app
from app.db.models import BotUser, Setting, ShopWallet
from app.services import setup_wizard
from app.services.bot_migration import progress, runner, shop_files, transfer
from app.services.bot_migration.writer import APPROVE_KEY
from app.services.pasarguard import PasarGuardError
from tests.bot_migration_support import (
    MAIN_TOKEN,
    OWNER,
    PANEL_URL,
    REP,
    SHOP_BUYER,
    FakePanel,
    dump,
    mirza_tables,
    write_mirza_archive,
    write_zip,
)
from tests.ddbot_support import ddbot_tables
from tests.postgres_support import PostgresTestCase

PAGE = "/setup/migrate"
CONNECTED = {"PG_BASE_URL": PANEL_URL, "PG_USERNAME": "owner", "PG_PASSWORD": "x", "WEB_PORT": "9000"}


def digest(text: str | bytes) -> str:
    return sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def sealed(code: str, path: Path) -> tuple[bytes, dict[str, str]]:
    """What the export script sends: the same openssl command and the same digests."""
    done = subprocess.run(
        ["openssl", "enc", "-aes-256-ctr", "-pbkdf2", "-iter", "100000", "-md", "sha256", "-salt", "-in", str(path), "-pass", "env:K"],
        capture_output=True, check=True, env={"K": digest(f"enc:{code}"), "PATH": "/usr/bin:/bin"},
    ).stdout
    return done, {"x-transfer-id": digest(f"id:{code}"), "x-transfer-seal": digest(digest(f"mac:{code}") + digest(done))}


class WizardCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "bot_migration"
        self.export = write_mirza_archive(Path(folder.name) / "export.tar.gz")
        self.values: dict[str, str] = dict(CONNECTED)
        self.panel = FakePanel("buyer_1", "shop_1")
        self.is_old_bot_on = False
        self._start_patches(Path(folder.name))
        self.app = create_api_app()
        self.client = self.browser("127.0.0.1")
        self.addAsyncCleanup(runner.wait_until_idle)

    def _start_patches(self, root: Path) -> None:
        files = {name: self.folder / getattr(progress, name).name for name in ("BUNDLE_FILE", "STATE_FILE", "IDENTITY_FILE", "REPORT_FILE", "SHOP_WALLETS_FILE")}
        patches = [patch.object(module, "FOLDER", self.folder) for module in (progress, runner)]
        for module in (progress, runner, setup_migration_pages, shop_files):
            patches += [patch.object(module, name, path) for name, path in files.items() if hasattr(module, name)]
        patches += [
            patch.object(transfer, "TRANSFER_FILE", self.folder / "transfer.json"),
            patch.object(setup_wizard, "SETUP_GATE_META_FILE", root / "gate.json"),
            patch.object(setup_wizard, "SETUP_GATE_FILE", root / "gate"),
            patch.object(setup_wizard, "SETUP_ENTRY_FILE", root / "entry"),
            patch.object(runner, "SessionLocal", self.Session), patch.object(runner, "get_pg", lambda: self.panel),
            patch.object(runner, "old_bot_listens", AsyncMock(side_effect=lambda _token: self.is_old_bot_on)),
            patch.object(runner, "reset_pg"), patch.object(runner, "ensure_web_secret", return_value="secret"),
            patch.object(runner, "get_settings", return_value=MagicMock(pg_base_url=PANEL_URL)),
            patch.object(progress, "current_setup_values", side_effect=lambda: dict(self.values)),
            patch("app.api.setup_pages.current_setup_values", side_effect=lambda: dict(self.values)),
            patch("app.api.setup_pages.is_setup_complete", return_value=False),
            patch("app.api.app.is_setup_complete", return_value=False), patch.object(setup_wizard, "is_setup_complete", return_value=False),
            patch.object(setup_migration_pages, "begin_setup"), patch("app.api.setup_pages.begin_setup"),
            patch.object(runner, "_task", None), patch.object(runner, "_changing", asyncio.Lock()),
        ]
        for one in patches:
            one.start()
            self.addCleanup(one.stop)

    def browser(self, address: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=(address, 50000)), base_url="http://203.0.113.9:9000",
            headers={"origin": "http://203.0.113.9:9000"},
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def upload(self) -> httpx.Response:
        return await self.client.post(f"{PAGE}/upload", files={"file": ("e.tar.gz", self.export.read_bytes())})

    async def check(self, **form: object) -> dict:
        response = await self.client.post(f"{PAGE}/check", data=form)
        self.assertEqual(response.headers["location"], PAGE)
        await runner.wait_until_idle()
        return progress.load_state()

    async def people(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count(BotUser.id))) or 0)


class WizardFlowTests(WizardCase):
    async def test_a_file_is_checked_then_imported_and_its_secrets_are_deleted(self) -> None:
        self.assertIn("ok=", (await self.upload()).headers["location"])
        page = (await self.client.get(PAGE)).text
        self.assertIn("فایل ربات میرزا", page)
        self.assertNotIn(MAIN_TOKEN, page)

        state = await self.check(gb_price="2,000")
        self.assertEqual((state["phase"], state["preview"]["services"], state["preview"]["blockers"]), ("ready", 2, []))
        self.assertEqual(await self.people(), 0, "a check stores nothing")
        self.assertIn("نتیجهٔ بررسی", (await self.client.get(PAGE)).text)

        await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        await runner.wait_until_idle()
        state = progress.load_state()
        self.assertEqual((state["phase"], state["result"]["users"], state["result"]["balance_total"]), ("done", 6, 711000))
        self.assertEqual(await self.people(), 6)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["report.csv", "state.json"])
        self.assertNotIn(MAIN_TOKEN, (self.folder / "state.json").read_text(encoding="utf-8"))
        page = (await self.client.get(PAGE)).text
        self.assertIn("انتقال کامل شد", page)
        self.assertIn("نماینده‌ها را زود تأیید کنید", page)
        report = await self.client.get(f"{PAGE}/report")
        self.assertIn("gone_1", report.content.decode("utf-8-sig"))

    async def shop_file(self, representative: object, files: dict[str, str]) -> str:
        path = write_zip(self.folder.parent / "shop.zip", files)
        response = await self.client.post(
            f"{PAGE}/shop-file", data={"representative": str(representative)}, files={"file": ("shop.zip", path.read_bytes())},
        )
        return response.headers["location"]

    async def test_a_backup_of_one_representatives_bot_goes_to_the_one_the_operator_picks(self) -> None:
        write_zip(self.export, {"database.sql": dump(mirza_tables()), "pgclock_source.json": '{"bot_stopped": true}'})
        await self.upload()
        self.assertIn("@RepShopBot", (await self.client.get(PAGE)).text)
        wallet = {f"data/{SHOP_BUYER}/{SHOP_BUYER}.json": '{"Balance": 15000}'}
        self.assertIn("err=", await self.shop_file(OWNER, wallet), "not a representative without wallets")
        self.assertIn("err=", await self.shop_file(REP, {"product.json": "{}"}), "a file without wallets")
        self.assertIn("err=", await self.shop_file(REP, {f"data/{SHOP_BUYER}/{SHOP_BUYER}.json": "broken"}))
        two = {f"{bot}/data/{SHOP_BUYER}/{SHOP_BUYER}.json": '{"Balance": 1}' for bot in ("a", "b")}
        self.assertIn("err=", await self.shop_file(REP, two), "backups of two bots in one file")
        self.assertIn("ok=", await self.shop_file(REP, wallet))
        self.assertNotIn("setup-migrate-shops", (await self.client.get(PAGE)).text)

        state = await self.check(gb_price="2000")
        self.assertNotIn("shop_balances_missing", {issue["kind"] for issue in state["issues"]})
        await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        await runner.wait_until_idle()
        self.assertEqual(progress.load_state()["result"]["balance_total"], 711000)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(ShopWallet.balance)), 15000)
        self.assertFalse((self.folder / "shop_wallets.json").exists())

    async def test_representatives_are_approved_by_themselves_only_when_the_operator_asks(self) -> None:
        await self.upload()
        self.assertFalse((await self.check(gb_price="2000"))["preview"]["approve_representatives"])
        state = await self.check(gb_price="2000", approve_representatives="1")
        self.assertTrue(state["preview"]["approve_representatives"])
        await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        await runner.wait_until_idle()
        async with self.Session() as session:
            waiting = json.loads(await session.scalar(select(Setting.value).where(Setting.key == APPROVE_KEY)))
        self.assertEqual(len(waiting), 2)

    async def test_a_test_export_is_named_as_one(self) -> None:
        for stopped, shown in ((False, True), (True, False)):
            files = {"database.sql": dump(mirza_tables()), "pgclock_source.json": json.dumps({"bot_stopped": stopped})}
            write_zip(self.export, files)
            await self.upload()
            with self.subTest(stopped=stopped):
                self.assertEqual("این خروجی آزمایشی است" in (await self.client.get(PAGE)).text, shown)

    async def start(self, **form: object) -> str:
        response = await self.client.post(f"{PAGE}/start", data={"confirm": "1", **form})
        await runner.wait_until_idle()
        return response.headers["location"]

    async def test_only_an_export_of_a_stopped_bot_is_imported(self) -> None:
        write_zip(self.export, {"database.sql": dump(mirza_tables()), "pgclock_source.json": '{"bot_stopped": false}'})
        await self.upload()
        await self.check(gb_price="2000")
        self.assertNotIn("setup-migrate-start", (await self.client.get(PAGE)).text)
        self.assertIn("err=", await self.start(confirm_stopped="1"))
        write_zip(self.export, {"database.sql": dump(mirza_tables())})
        await self.upload()
        await self.check(gb_price="2000")
        self.assertIn("setup-migrate-stopped", (await self.client.get(PAGE)).text)
        self.assertIn("err=", await self.start(), "the file does not say that the bot was stopped")
        self.assertEqual(await self.people(), 0)
        self.assertEqual(await self.start(confirm_stopped="1"), PAGE)
        self.assertEqual(await self.people(), 6)

    async def test_an_old_bot_that_still_receives_messages_stops_the_import(self) -> None:
        await self.upload()
        await self.check(gb_price="2000")
        self.is_old_bot_on = True
        await self.start()
        state = progress.load_state()
        self.assertEqual((state["phase"], state["error"], await self.people()), ("ready", runner.STILL_ON, 0))

    async def test_a_file_without_the_token_asks_about_the_bot_typed_in_the_wizard(self) -> None:
        write_zip(self.export, {"database.sql": dump(mirza_tables())})
        self.values["BOT_TOKEN"] = MAIN_TOKEN
        await self.upload()
        await self.check(gb_price="2000")
        with patch.object(runner, "old_bot_listens", AsyncMock(side_effect=lambda token: token == MAIN_TOKEN)):
            await self.start(confirm_stopped="1")
        self.assertEqual((progress.load_state()["error"], await self.people()), (runner.STILL_ON, 0))
        page = (await self.client.get(PAGE)).text
        self.assertIn("/deleteWebhook", page, "a stopped bot keeps its webhook, so the page says how to remove it")
        self.assertNotIn(MAIN_TOKEN, page)

    async def test_a_ddbot_database_goes_through_the_whole_wizard(self) -> None:
        write_zip(self.export, {"ddbot.sql": dump(ddbot_tables())})
        await self.upload()
        self.assertIn("فایل ربات ddbot", (await self.client.get(PAGE)).text)
        state = await self.check(gb_price="2000")
        self.assertEqual((state["preview"]["services"], state["summary"]["missing_shops"]), (1, []))
        page = (await self.client.get(PAGE)).text
        self.assertIn("پلن با حجم دلخواه", page)
        self.assertIn("setup-migrate-stopped", page, "such a file cannot say that the bot was stopped")
        self.assertEqual(await self.start(confirm_stopped="1"), PAGE)
        self.assertEqual(await self.people(), len(ddbot_tables()["user"]))

    async def test_an_import_needs_the_confirmation_and_a_finished_check(self) -> None:
        await self.upload()
        early = await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        self.assertIn("err=", early.headers["location"])
        await self.check(gb_price="2000")
        self.assertIn("err=", (await self.client.post(f"{PAGE}/start", data={})).headers["location"])
        self.assertEqual(await self.people(), 0)

    async def test_a_missing_price_is_asked_for_and_nothing_is_imported_without_it(self) -> None:
        self.export.write_text(dump({**mirza_tables(), "botsaz": []}), encoding="utf-8")
        await self.upload()
        state = await self.check()
        self.assertEqual(len(state["preview"]["blockers"]), 1)
        await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        await runner.wait_until_idle()
        self.assertEqual((progress.load_state()["phase"], await self.people()), ("ready", 0))

    async def test_a_panel_that_does_not_answer_is_said_and_can_be_retried(self) -> None:
        await self.upload()
        with patch.object(self.panel, "get_users", AsyncMock(side_effect=PasarGuardError("secret-host refused", status_code=502))):
            state = await self.check(gb_price="2000")
        self.assertEqual(state["phase"], "uploaded")
        self.assertTrue(state["error"])
        self.assertEqual((await self.check(gb_price="2000"))["phase"], "ready")

    async def test_a_panel_that_goes_away_during_the_import_leaves_nothing_and_can_be_retried(self) -> None:
        await self.upload()
        await self.check(gb_price="2000")
        with patch.object(self.panel, "get_users", AsyncMock(side_effect=PasarGuardError("gone", status_code=503))):
            await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
            await runner.wait_until_idle()
        state = progress.load_state()
        self.assertEqual((state["phase"], bool(state["error"]), await self.people()), ("ready", True, 0))
        await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        await runner.wait_until_idle()
        self.assertEqual((progress.load_state()["phase"], await self.people()), ("done", 6))

    async def test_a_step_cut_off_by_a_restart_can_be_started_again(self) -> None:
        await self.upload()
        saved = json.loads(progress.STATE_FILE.read_text(encoding="utf-8"))
        progress.STATE_FILE.write_text(json.dumps({**saved, "phase": "importing", "boot_id": "older"}), encoding="utf-8")
        state = progress.load_state()
        self.assertEqual((state["phase"], state["error"]), ("ready", progress.INTERRUPTED))

    async def test_an_import_saved_just_before_a_restart_counts_as_done(self) -> None:
        await self.upload()
        ready = await self.check(gb_price="2000")
        await self.client.post(f"{PAGE}/start", data={"confirm": "1"})
        await runner.wait_until_idle()
        progress.STATE_FILE.write_text(json.dumps({**ready, "phase": "importing", "boot_id": "older"}), encoding="utf-8")
        answer = (await self.client.get(f"{PAGE}/status")).json()
        self.assertEqual((answer["phase"], await self.people()), ("done", 6))

    async def test_text_from_the_old_bot_is_escaped_on_the_page(self) -> None:
        tables = mirza_tables()
        tables["marzban_panel"][0]["name_panel"] = tables["invoice"][0]["Service_location"] = "<script>x</script>"
        self.export.write_text(dump(tables), encoding="utf-8")
        await self.upload()
        await self.check(gb_price="2000")
        page = (await self.client.get(PAGE)).text
        self.assertIn("&lt;script&gt;x", page)
        self.assertNotIn("<script>x", page)

    async def test_a_file_that_is_not_an_export_is_refused_and_not_kept(self) -> None:
        self.export.write_bytes(b"not an export")
        self.assertIn("err=", (await self.upload()).headers["location"])
        self.assertEqual([path.name for path in self.folder.iterdir()], [])

    async def test_a_check_waits_for_a_file_that_is_just_arriving(self) -> None:
        await self.upload()
        accept = runner._accept

        def slowly(received: Path) -> dict:
            time.sleep(0.6)
            return accept(received)

        with patch.object(runner, "_accept", slowly):
            arriving = asyncio.create_task(self.upload())
            await asyncio.sleep(0.2)
            state = await self.check(gb_price="2000")
            await arriving
        self.assertEqual((state["phase"], progress.load_state()["phase"]), ("ready", "ready"))

    async def test_starting_over_forgets_the_file(self) -> None:
        await self.upload()
        await self.client.post(f"{PAGE}/reset")
        self.assertFalse(progress.migration_pending())
        self.assertEqual(progress.saved_identity().token, "")


class WizardSetupTests(WizardCase):
    async def test_the_old_bots_sign_in_fills_the_bot_step_without_showing_the_token(self) -> None:
        self.values = {"WEB_PORT": "9000"}
        await self.upload()
        page = (await self.client.get("/setup?step=2")).text
        self.assertIn("OldShopBot", page)
        self.assertNotIn(MAIN_TOKEN, page)
        with patch("app.api.setup_pages.update_env_keys") as saved, patch("app.api.setup_pages.ensure_web_secret"):
            await self.client.post("/setup/bot", data={"bot_token": "", "bot_username": "OldShopBot", "admin_ids": str(OWNER)})
        saved.assert_called_once_with({"BOT_TOKEN": MAIN_TOKEN, "BOT_USERNAME": "OldShopBot", "ADMIN_IDS": str(OWNER)})

    async def test_connecting_the_panel_leads_back_to_a_waiting_migration(self) -> None:
        form = {"pg_base_url": PANEL_URL}
        answers = []
        with patch("app.api.setup_pages._pg_values", AsyncMock(return_value={})), patch("app.api.setup_pages.update_env_keys"), \
                patch("app.api.setup_pages.ensure_web_secret"), patch("app.api.setup_pages.clear_platform_pg_capability_cache"):
            answers.append((await self.client.post("/setup/other", data=form)).headers["location"])
            await self.upload()
            answers.append((await self.client.post("/setup/other", data=form)).headers["location"])
        self.assertEqual(answers, ["/setup?step=4", PAGE])

    async def test_a_check_waits_for_the_panel_connection(self) -> None:
        self.values = {}
        await self.upload()
        self.assertIn("err=", (await self.client.post(f"{PAGE}/check", data={})).headers["location"])


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command")
class TransferTests(WizardCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.page = (await self.client.get(PAGE)).text
        self.code = transfer.current_code().code
        self.server = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=("198.51.100.4", 40000)), base_url="http://203.0.113.9:9000")
        self.addAsyncCleanup(self.server.aclose)

    async def test_the_page_shows_a_command_for_this_panel(self) -> None:
        self.assertIn(f"--to http://203.0.113.9:9000 --code {self.code}", self.page)

    async def test_the_first_page_says_what_does_not_move(self) -> None:
        self.assertIn("تیکت‌ها، پرداخت‌های تأییدنشده و موجودی منفی.", self.page)

    async def test_the_command_uses_https_when_a_trusted_proxy_ends_it(self) -> None:
        settings = MagicMock(trust_proxy=True, web_port=9000)
        with patch("app.api.app.get_settings", return_value=settings):
            page = (await self.client.get(PAGE, headers={"x-forwarded-proto": "https"})).text
        self.assertIn("--to https://203.0.113.9:9000 --code", page)

    async def test_the_old_server_delivers_once_with_the_code(self) -> None:
        body, headers = sealed(self.code, self.export)
        first = await self.server.post(f"{PAGE}/receive", content=body, headers=headers)
        self.assertEqual((first.status_code, first.json()["ok"]), (200, True))
        self.assertEqual(progress.load_state()["phase"], "uploaded")
        again = await self.server.post(f"{PAGE}/receive", content=body, headers=headers)
        self.assertNotEqual(again.status_code, 200)

    async def test_a_sender_without_the_code_does_not_pass_the_gate(self) -> None:
        body, headers = sealed("0" * 64, self.export)
        for tried in (headers, {}, {"x-transfer-id": "é".encode("latin-1").decode("latin-1")}):
            with self.subTest(tried=tried):
                answer = await self.server.post(f"{PAGE}/receive", content=body, headers=httpx.Headers(tried, encoding="latin-1"))
                self.assertEqual(answer.status_code, 403)
        self.assertEqual(progress.load_state()["phase"], "empty")

    async def test_the_code_opens_no_other_wizard_page(self) -> None:
        _body, headers = sealed(self.code, self.export)
        for method, path in (("GET", PAGE), ("GET", "/setup"), ("POST", f"{PAGE}/reset"), ("GET", f"{PAGE}/receive")):
            with self.subTest(path=path):
                self.assertEqual((await self.server.request(method, path, headers=headers)).status_code, 403)

    async def test_a_changed_or_cut_file_is_refused_and_the_code_stays_usable(self) -> None:
        body, headers = sealed(self.code, self.export)
        for changed in (body[:-1] + bytes([body[-1] ^ 1]), body[:-10], b""):
            answer = await self.server.post(f"{PAGE}/receive", content=changed, headers=headers)
            self.assertEqual(answer.status_code, 422)
        self.assertEqual((await self.server.post(f"{PAGE}/receive", content=body, headers=headers)).status_code, 200)

    async def test_an_expired_code_is_refused(self) -> None:
        body, headers = sealed(self.code, self.export)
        with patch.object(transfer.time, "time", return_value=time.time() + transfer.CODE_TTL_SEC + 1):
            self.assertEqual((await self.server.post(f"{PAGE}/receive", content=body, headers=headers)).status_code, 403)

    async def test_a_file_over_the_limit_is_dropped(self) -> None:
        body, headers = sealed(self.code, self.export)
        with patch.object(setup_migration_pages, "MAX_UPLOAD_BYTES", 100):
            self.assertEqual((await self.server.post(f"{PAGE}/receive", content=body, headers=headers)).status_code, 422)
        self.assertEqual([path.name for path in self.folder.iterdir()], ["transfer.json"])

    async def test_the_page_keeps_the_setup_link_open_but_not_forever(self) -> None:
        token = setup_wizard.create_setup_gate_session()
        meta = json.loads(setup_wizard.SETUP_GATE_META_FILE.read_text(encoding="utf-8"))
        now = meta["created_at"]
        with patch.object(setup_wizard.time, "time", return_value=now + 600):
            self.assertEqual(setup_wizard.extend_setup_gate(), setup_wizard.SETUP_GATE_TTL_SEC)
            self.assertTrue(setup_wizard.setup_gate_ok(token))
        with patch.object(setup_wizard.time, "time", return_value=now + 1600):
            self.assertEqual(setup_wizard.extend_setup_gate(), 0, "an expired link is not revived")
        setup_wizard._write_gate_meta(token, created_at=now - setup_wizard.SETUP_GATE_MAX_SEC, expires_at=now + 60)
        with patch.object(setup_wizard.time, "time", return_value=now):
            self.assertLessEqual(setup_wizard.extend_setup_gate(), 60)


class SimultaneousTests(WizardCase):
    async def test_two_presses_start_one_import(self) -> None:
        await self.upload()
        await self.check(gb_price="2000")
        with patch.object(runner, "_import", wraps=runner._import) as started:
            await asyncio.gather(*(self.client.post(f"{PAGE}/start", data={"confirm": "1"}) for _ in range(3)))
            await runner.wait_until_idle()
        self.assertEqual((started.call_count, await self.people()), (1, 6))


if __name__ == "__main__":
    unittest.main()
