"""Links customers saved from the old bot: they open the right service, end with a link change, and cannot be guessed."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import socket
import ssl
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import delete, inspect, select, text

from app.api import old_link_pages, old_links_server, old_links_settings_pages
from app.db.models import BotUser, OldServiceLink, Setting, UserService
from app.services import old_links_domain, ssl_certs
from app.services.bot_migration.planning import Choices, build_plan
from app.services.bot_migration.panel_snapshot import read_panel
from app.services.bot_migration.writer import write_plan
from app.services.old_service_links import OLD_LINK_DOMAIN_KEY, MissLimiter, old_link_target
from app.services.subscription_link_store import LinkScope, PanelLink, save_links, store_revoked_link
from tests.bot_migration_support import PANEL_URL, FakePanel, mirza_tables
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.test_bot_migration_import import kinds, source

ROOT = Path(__file__).resolve().parents[1]
TARGET = "https://sub.example/sub/PANELTOKEN"
SHOP = 7


class LinkCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([BotUser(id=1, telegram_id=1001, referral_code="c"), BotUser(id=SHOP, telegram_id=1007, referral_code="s")])
            await session.flush()
            session.add_all([
                UserService(id=10, bot_user_id=1, pg_user_id=500, pg_username="a", subscription_url=TARGET),
                UserService(id=11, bot_user_id=1, pg_user_id=501, pg_username="b", subscription_url=TARGET + "2", shop_id=SHOP),
                UserService(id=12, bot_user_id=1, pg_user_id=502, pg_username="c", subscription_url="vless://x"),
                UserService(id=13, bot_user_id=1, pg_user_id=503, pg_username="d", subscription_url=TARGET, is_cancelled=True),
            ])
            await session.flush()
            session.add_all([
                OldServiceLink(token="ab12cd34", service_id=10), OldServiceLink(token="00ff00ff", service_id=10),
                OldServiceLink(token="beef0011", service_id=11), OldServiceLink(token="beef0012", service_id=12),
                OldServiceLink(token="beef0013", service_id=13),
            ])
            await session.commit()

    async def left(self) -> set[str]:
        async with self.Session() as session:
            return set(await session.scalars(select(OldServiceLink.token)))


class OldLinkRouteTests(LinkCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()

        async def get_db():
            async with self.Session() as session:
                yield session

        patcher = patch.object(old_link_pages, "_misses", MissLimiter(limit=3))
        patcher.start()
        self.addCleanup(patcher.stop)
        app = FastAPI()
        old_link_pages.register_old_link_routes(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://old.example.com")
        self.addAsyncCleanup(self.client.aclose)

    async def test_every_address_the_old_bots_gave_opens_the_link_of_today(self) -> None:
        for path in ("/sub/ab12cd34", "/sub/AB12CD34", "/faoxima/sub/ab12cd34", "/shop_bot/sub/00ff00ff"):
            with self.subTest(path=path):
                answer = await self.client.get(path)
                self.assertEqual((answer.status_code, answer.headers["location"]), (302, TARGET))
                self.assertEqual(answer.headers["cache-control"], "no-store")

    async def test_unknown_cancelled_and_unusable_links_open_nothing(self) -> None:
        for path in ("/sub/deadbeef", "/sub/beef0012", "/sub/beef0013"):
            with self.subTest(path=path):
                self.assertEqual((await self.client.get(path)).status_code, 404)

    async def test_trying_ids_is_stopped_before_one_opens(self) -> None:
        for number in range(3):
            await self.client.get(f"/sub/dead000{number}")
        self.assertEqual((await self.client.get("/sub/ab12cd34")).status_code, 429)

    def test_the_request_log_does_not_keep_the_id(self) -> None:
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                                   ("1.2.3.4:5", "GET", "/bot/sub/ab12cd34", "1.1", 302), None)
        for log_filter in logging.getLogger("uvicorn.access").filters:
            log_filter.filter(record)
        self.assertNotIn("ab12cd34", record.getMessage())
        self.assertIn("/bot/sub/", record.getMessage())


class LinkChangeTests(LinkCase):
    async def test_a_changed_link_ends_the_old_address_of_that_service_only(self) -> None:
        async with self.Session() as session:
            await save_links(session, {500: PanelLink(TARGET + "new", "PANELTOKENnew")}, scope=LinkScope(shop_id=None))
            await session.commit()
            self.assertIsNone(await old_link_target(session, "ab12cd34"))
        self.assertEqual(await self.left(), {"beef0011", "beef0012", "beef0013"})

    async def test_a_revoke_whose_new_link_was_not_read_still_ends_the_old_address(self) -> None:
        panel = AsyncMock()
        panel.get_user_by_id.side_effect = TimeoutError
        async with self.Session() as session:
            await store_revoked_link(session, panel, pg_user_id=501, revoke_response={}, scope=LinkScope(shop_id=SHOP))
        self.assertNotIn("beef0011", await self.left())

    async def test_another_shop_cannot_end_the_link(self) -> None:
        async with self.Session() as session:
            await save_links(session, {500: PanelLink(TARGET, "T")}, scope=LinkScope(shop_id=SHOP))
            await session.commit()
        self.assertIn("ab12cd34", await self.left())

    async def test_a_deleted_service_takes_its_old_links_along(self) -> None:
        async with self.Session() as session:
            await session.execute(delete(UserService).where(UserService.id == 10))
            await session.commit()
        self.assertNotIn("ab12cd34", await self.left())


class LimiterTests(unittest.TestCase):
    def test_remembers_a_bounded_number_of_addresses_and_forgets_after_the_window(self) -> None:
        limiter = MissLimiter(limit=1, window=10, max_keys=2)
        with patch("app.services.old_service_links.time.monotonic", return_value=100.0) as clock:
            for key in ("a", "b", "c"):
                limiter.miss(key)
            self.assertEqual([limiter.is_blocked(key) for key in "abc"], [False, True, True])
            clock.return_value = 111.0
            self.assertFalse(limiter.is_blocked("c"))


class ImportTests(PostgresTestCase):
    async def test_every_row_of_a_service_keeps_its_link_and_the_owner_is_told(self) -> None:
        tables = mirza_tables()
        tables["marzban_panel"][0]["subvip"] = "onsubvip"
        tables["invoice"][0]["id_invoice"] = "AB12cd34"
        tables["invoice"].append({**tables["invoice"][0], "id_invoice": "00ff00ff", "time_sell": 1600000000})
        tables["invoice"].append({**tables["invoice"][0], "id_invoice": "99999999", "Status": "removebyadmin"})
        data = source(tables)
        data.link_domain = "old.example.com"
        plan = build_plan(data, await read_panel(FakePanel("buyer_1", "shop_1")), Choices(gb_price=2000), panel_url=PANEL_URL)
        self.assertEqual(kinds(plan)["bot_links"], ["2"])
        async with self.Session() as session:
            await write_plan(session, plan, phone_secret="s")
            rows = (await session.execute(
                select(OldServiceLink.token, UserService.pg_username).join(UserService, UserService.id == OldServiceLink.service_id)
            )).all()
            saved = await session.scalar(select(Setting.value).where(Setting.key == OLD_LINK_DOMAIN_KEY))
        self.assertEqual({token: name for token, name in rows}, {"ab12cd34": "buyer_1", "00ff00ff": "buyer_1", "inv2": "shop_1"})
        self.assertEqual(saved, "old.example.com")

    async def test_the_owner_is_not_told_when_the_old_bot_gave_the_panels_own_links(self) -> None:
        plan = build_plan(source(), await read_panel(FakePanel("buyer_1", "shop_1")), Choices(gb_price=2000), panel_url=PANEL_URL)
        self.assertNotIn("bot_links", kinds(plan))


class MigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_and_downgrade_keeps_the_services(self) -> None:
        spec = importlib.util.spec_from_file_location("old_links", ROOT / "alembic/versions/0220_old_service_links.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(text("CREATE TABLE user_services (id SERIAL PRIMARY KEY)"))
            conn.execute(text("INSERT INTO user_services DEFAULT VALUES"))
            migration.upgrade()
            conn.execute(text("INSERT INTO old_service_links VALUES ('ab12cd34', 1)"))
            migration.upgrade()
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM old_service_links")), 1)
            self.assertEqual([i["name"] for i in inspect(conn).get_indexes("old_service_links")], ["ix_old_service_links_service_id"])
            migration.downgrade()
            migration.downgrade()
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM user_services")), 1)


def certificate(folder: Path, name: str) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    cert, key = folder / "fullchain.pem", folder / "privkey.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "90",
         "-subj", f"/CN={name}", "-addext", f"subjectAltName=DNS:{name}", "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    return cert, key


class DomainCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.certs = Path(folder.name)
        for name, value in (("CERT_DIR", self.certs), ("META_PATH", self.certs / "meta.json"), ("WEBROOT_DIR", self.certs / "www"),
                            ("PROGRESS_PATH", self.certs / "progress.json"), ("LIVE_CERT", self.certs / "fullchain.pem"),
                            ("LIVE_KEY", self.certs / "privkey.pem")):
            patcher = patch.object(ssl_certs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def connect(self, domain: str = "old.example.com", issued: tuple[bool, str] = (True, "")) -> AsyncMock:
        def copy(name: str, cert: Path, _key: Path) -> bool:
            certificate(cert.parent, name)
            return True

        with patch.object(ssl_certs, "certbot_available", return_value=True), \
                patch.object(ssl_certs, "_certbot_issue", return_value=issued) as issue, \
                patch.object(ssl_certs, "copy_lineage", side_effect=copy):
            old_links_domain.connect(domain, "ops@example.com")
        return issue


class DomainTests(DomainCase):
    def test_the_panels_own_domain_needs_no_second_certificate(self) -> None:
        certificate(self.certs, "bot.example.com")
        ssl_certs.write_meta({"domain": "bot.example.com", "ssl_enabled": True})
        self.connect("BOT.example.com").assert_not_called()
        self.assertIsNone(old_links_domain.own_certificate())
        self.assertEqual(old_links_domain.served_certificate(), ssl_certs.resolve_cert_paths())

    def test_a_failed_certificate_leaves_the_connected_domain_as_it_was(self) -> None:
        self.connect()
        with self.assertRaises(ValueError):
            self.connect("other.example.com", issued=(False, "DNS problem"))
        self.assertEqual(old_links_domain.read_domain()["domain"], "old.example.com")

    def test_bad_input_is_refused_before_anything_runs(self) -> None:
        for domain, email in (("bad domain", "a@example.com"), ("old.example.com", "-x@example.com"), ("old.example.com", "")):
            with self.subTest(domain=domain, email=email), self.assertRaises(ValueError):
                old_links_domain.connect(domain, email)
        self.assertEqual(old_links_domain.read_domain(), {})

    def test_it_is_renewed_only_near_its_end_and_a_failure_is_kept_for_the_owner(self) -> None:
        self.connect()
        self.assertFalse(old_links_domain.renew_if_due())
        near_the_end = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + 80 * 86400, timezone.utc)
        with patch.object(ssl_certs, "certbot_available", return_value=True), \
                patch.object(ssl_certs, "_certbot_issue", return_value=(False, "no")):
            self.assertFalse(old_links_domain.renew_if_due(near_the_end))
        self.assertEqual(old_links_domain.read_domain()["error"], old_links_domain.RENEWAL_FAILED)
        with patch.object(old_links_domain, "_issue"):
            self.assertTrue(old_links_domain.renew_if_due(near_the_end))
        self.assertEqual(old_links_domain.read_domain()["error"], "")

    async def test_a_try_that_fails_is_told_and_frees_the_certificate_job(self) -> None:
        self.assertTrue(ssl_certs.claim_job())
        with patch.object(old_links_domain, "connect", side_effect=ValueError("دلیل")):
            await old_links_settings_pages._connect("old.example.com", "a@example.com")
        self.addCleanup(old_links_settings_pages._last.update, error="")
        self.assertFalse(ssl_certs.job_running())
        self.assertEqual(old_links_settings_pages._last["error"], "دلیل")
        progress = ssl_certs.read_progress()
        self.assertEqual((progress["done"], progress["ok"], progress["message"]), (True, False, "دلیل"))


class ServerTests(DomainCase):
    async def asyncSetUp(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        settings = type("S", (), {"web_host": "127.0.0.1", "web_port": 9000})()
        for patcher in (patch.object(old_links_server, "HTTPS_PORT", self.port),
                        patch.object(old_links_server, "get_settings", return_value=settings),
                        patch.object(old_link_pages, "old_link_target", AsyncMock(return_value=TARGET))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = old_links_server.OldLinksServer()
        self.addAsyncCleanup(self.server.stop)

    async def test_nothing_listens_until_a_domain_is_connected(self) -> None:
        await self.server.restart()
        self.assertFalse(self.server.is_running)

    async def test_the_old_domain_is_answered_and_only_with_its_links(self) -> None:
        self.connect()
        await self.server.restart()
        await asyncio.sleep(0.3)
        async with httpx.AsyncClient(verify=False, trust_env=False) as client:
            answer = await client.get(f"https://127.0.0.1:{self.port}/sub/ab12cd34")
            self.assertEqual((answer.status_code, answer.headers["location"]), (302, TARGET))
            self.assertEqual((await client.get(f"https://127.0.0.1:{self.port}/login")).status_code, 404)
        await self.server.restart()
        self.assertTrue(self.server.is_running, "a renewed certificate is taken without a restart of the service")
        await self.server.stop()
        self.assertFalse(self.server.is_running)

    async def test_a_taken_port_is_explained_and_the_panel_keeps_running(self) -> None:
        self.connect()
        with socket.socket() as other:
            other.bind(("127.0.0.1", self.port))
            other.listen()
            await self.server.restart()
        self.assertEqual(self.server.error, old_links_server.PORT_TAKEN)

    def test_a_panel_on_port_443_answers_each_name_with_its_own_certificate(self) -> None:
        self.connect()
        panel = old_links_domain.load_context(certificate(self.certs / "panel", "panel.example.com"))
        old_links_server.serve_old_domain(panel)
        for name in ("panel.example.com", "old.example.com"):
            with self.subTest(name=name):
                self.assertIn(name.encode(), _certificate_for(panel, name))


def _certificate_for(server_context: ssl.SSLContext, name: str) -> bytes:
    """The certificate a visitor asking for ``name`` gets, over an in-memory connection."""
    client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_context.check_hostname, client_context.verify_mode = False, ssl.CERT_NONE
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(to_client, to_server, server_hostname=name)
    server = server_context.wrap_bio(to_server, to_client, server_side=True)
    for _ in range(4):
        for side in (client, server):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
    return client.getpeercert(binary_form=True) or b""


if __name__ == "__main__":
    unittest.main()
