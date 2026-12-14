"""Restoring a backup from the first-run wizard: it starts only after the check and the typed word, and once the
restored panel has booted the wizard ends with the login link (or goes on when the backup had no bot settings)."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from app.api.app import create_api_app
from app.services import setup_restore
from app.services.restore_preflight import BLOCK, OK, BackupFacts, Check, Preflight

SERVICE = "app.services.setup_restore"
ROUTES = "app.api.setup_restore_pages"
FACTS = BackupFacts(created_at="2026-12-01T10:00:00+00:00", app_version="1.4.0", app_channel="main", size=10,
                    include_env=True, public_host="", note="")
READY = Preflight(FACTS, [Check(OK, "نسخهٔ پنل با بکاپ سازگار است")])
BLOCKED = Preflight(FACTS, [Check(BLOCK, "نسخهٔ پنل قدیمی‌تر از بکاپ است", "<b>x</b>")], "dev")


class WizardRestoreServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.marker = folder / "setup_restore.json"
        self.backup = folder / "pgclock_backup_1.zip"
        self.backup.write_bytes(b"zip")
        stack.enter_context(patch(f"{SERVICE}.MARKER", self.marker))
        stack.enter_context(patch(f"{SERVICE}.get_backup_path", lambda backup_id: self.backup if backup_id == "1" else None))
        stack.enter_context(patch(f"{SERVICE}.detect_server_ip", return_value="203.0.113.5"))
        self.report = stack.enter_context(patch(f"{SERVICE}.preflight", return_value=READY))
        self.start = stack.enter_context(patch(f"{SERVICE}.start_restore_async", return_value={"ok": True}))
        self.status = stack.enter_context(patch(f"{SERVICE}.resolve_stale_restore_status", return_value={"state": "idle"}))
        self.complete = stack.enter_context(patch(f"{SERVICE}.mark_setup_complete"))
        self.ready = stack.enter_context(patch(f"{SERVICE}.has_login_and_bot", return_value=True))
        stack.enter_context(patch(f"{SERVICE}.setup_finish_login_url", return_value="http://203.0.113.5:9000/login"))

    def _write_marker(self, boot_id: str) -> None:
        self.marker.write_text(json.dumps({"boot_id": boot_id}), encoding="utf-8")

    def test_the_restore_does_not_start_without_the_typed_word(self) -> None:
        for phrase in ("", "restore", "ریستو", "1"):
            with self.assertRaises(setup_restore.WizardRestoreRefused):
                setup_restore.start_wizard_restore("1", restore_env=True, confirm_phrase=phrase)
        self.start.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_an_unknown_backup_or_a_blocked_check_does_not_start(self) -> None:
        with self.assertRaises(setup_restore.WizardRestoreRefused):
            setup_restore.start_wizard_restore("../etc", restore_env=True, confirm_phrase="ریستور")
        self.report.return_value = BLOCKED
        with self.assertRaises(setup_restore.WizardRestoreRefused):
            setup_restore.start_wizard_restore("1", restore_env=True, confirm_phrase="ریستور")
        self.start.assert_not_called()

    def test_a_started_restore_keeps_a_safety_backup_restarts_and_leaves_a_marker(self) -> None:
        setup_restore.start_wizard_restore("1", restore_env=True, confirm_phrase=" ریستور ")
        kwargs = self.start.call_args.kwargs
        self.assertTrue(kwargs["safety_backup"] and kwargs["restart"] and kwargs["restore_env"])
        self.assertEqual(json.loads(self.marker.read_text())["boot_id"], setup_restore.BOOT_ID)

    def test_a_restore_that_cannot_start_leaves_no_marker(self) -> None:
        self.start.return_value = {"ok": False, "error": "یک عملیات ریستور در حال اجراست"}
        with self.assertRaises(setup_restore.WizardRestoreRefused):
            setup_restore.start_wizard_restore("1", restore_env=False, confirm_phrase="ریستور")
        self.assertFalse(self.marker.exists())

    def test_nothing_finishes_without_a_marker_or_before_the_restart(self) -> None:
        self.assertIsNone(setup_restore.finish_wizard_restore())
        self._write_marker(setup_restore.BOOT_ID)
        self.assertIsNone(setup_restore.finish_wizard_restore())
        self._write_marker("older-boot")
        self.status.return_value = {"state": "running"}
        self.assertIsNone(setup_restore.finish_wizard_restore())
        self.complete.assert_not_called()

    def test_after_the_restart_setup_completes_once_with_the_login_link(self) -> None:
        self._write_marker("older-boot")
        finished = setup_restore.finish_wizard_restore()
        self.assertEqual(finished, setup_restore.WizardFinish(target="http://203.0.113.5:9000/login", complete=True))
        self.complete.assert_called_once()
        self.assertIsNone(setup_restore.finish_wizard_restore())
        self.complete.assert_called_once()

    def test_a_backup_without_bot_settings_returns_to_the_wizard(self) -> None:
        self._write_marker("older-boot")
        self.ready.return_value = False
        finished = setup_restore.finish_wizard_restore()
        self.assertEqual(finished.target, "/setup?step=2")
        self.assertFalse(finished.complete)
        self.complete.assert_not_called()

    def test_a_failed_restore_drops_the_marker_and_keeps_the_wizard_open(self) -> None:
        self._write_marker("older-boot")
        self.status.return_value = {"state": "error", "message": "rolled back"}
        self.assertIsNone(setup_restore.finish_wizard_restore())
        self.assertFalse(self.marker.exists())
        self.complete.assert_not_called()


class WizardRestoreRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        for module in ("app.api.app", "app.api.setup_pages"):
            stack.enter_context(patch(f"{module}.is_setup_complete", return_value=False))
        stack.enter_context(patch(f"{ROUTES}.begin_setup"))
        stack.enter_context(patch(f"{ROUTES}.finish_wizard_restore", return_value=None))
        stack.enter_context(patch(f"{ROUTES}.resolve_stale_restore_status", return_value={"state": "idle"}))
        stack.enter_context(patch(f"{ROUTES}.restore_in_progress", return_value=False))
        self.check = stack.enter_context(patch(f"{ROUTES}.check_backup", return_value=READY))
        self.start = stack.enter_context(patch(f"{ROUTES}.start_wizard_restore", MagicMock()))
        self.app = create_api_app()
        self.local = self._client(("127.0.0.1", 50000))

    def _client(self, peer: tuple[str, int]) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=peer),
                                   base_url="http://127.0.0.1:9000", headers={"origin": "http://127.0.0.1:9000"})
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_a_remote_visitor_without_the_setup_link_cannot_open_or_start_a_restore(self) -> None:
        remote = self._client(("198.51.100.9", 40000))
        page = await remote.get("/setup/restore")
        start = await remote.post("/setup/restore/start", data={"backup_id": "1", "confirm_phrase": "ریستور"})
        self.assertEqual(page.status_code, 403)
        self.assertEqual(start.status_code, 403)
        self.start.assert_not_called()

    async def test_the_check_page_shows_the_report_and_the_typed_word(self) -> None:
        page = await self.local.get("/setup/restore?check=1")
        self.assertEqual(page.status_code, 200)
        self.assertIn('action="/setup/restore/start"', page.text)
        self.assertIn('data-phrase="ریستور"', page.text)
        self.assertIn("نسخهٔ پنل با بکاپ سازگار است", page.text)

    async def test_a_blocked_backup_offers_no_start_and_escapes_its_text(self) -> None:
        self.check.return_value = BLOCKED
        page = await self.local.get("/setup/restore?check=1")
        self.assertNotIn('id="setup-restore-start"', page.text)
        self.assertNotIn("<b>x</b>", page.text)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page.text)

    async def test_a_refused_start_returns_to_the_check_with_its_reason(self) -> None:
        self.start.side_effect = setup_restore.WizardRestoreRefused("برای شروع ریستور باید «ریستور» را بنویسید.")
        response = await self.local.post("/setup/restore/start", data={"backup_id": "1", "confirm_phrase": "x"})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].startswith("/setup/restore?check=1&err="))

    async def test_a_started_restore_shows_its_progress(self) -> None:
        response = await self.local.post("/setup/restore/start",
                                         data={"backup_id": "1", "confirm_phrase": "ریستور", "restore_env": "1"})
        self.assertEqual(response.headers["location"], "/setup/restore")
        self.assertEqual(self.start.call_args.args, ("1",))
        self.assertTrue(self.start.call_args.kwargs["restore_env"])

    async def test_the_status_answers_with_the_finish_once_setup_completed(self) -> None:
        done = setup_restore.WizardFinish(target="http://203.0.113.5:9000/login", complete=True)
        with patch(f"{ROUTES}.finish_wizard_restore", return_value=done):
            body = (await self.local.get("/setup/restore/status")).json()
        self.assertEqual(body["finish"], {"target": "http://203.0.113.5:9000/login", "complete": True})

    async def test_a_finished_wizard_restore_sends_the_wizard_page_to_the_login(self) -> None:
        done = setup_restore.WizardFinish(target="http://203.0.113.5:9000/login", complete=True)
        with patch("app.api.setup_pages.finish_wizard_restore", return_value=done):
            response = await self.local.get("/setup")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "http://203.0.113.5:9000/login")
