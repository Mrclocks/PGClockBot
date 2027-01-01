"""The backup / restore settings page: its two sections, the restore check and the typed confirm word."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from app.services import backup
from app.services.restore_preflight import BLOCK, OK, BackupFacts, Check, Preflight
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

FACTS = BackupFacts(
    created_at="2026-12-01T10:00:00+00:00", app_version="1.4.0", app_channel="main", size=2048,
    include_env=True, public_host="panel.example.com", note="<b>before move</b>",
)
SAVED = {
    "id": "20261201-100000", "filename": "pgclock_backup_20261201-100000.zip", "size_human": "2.0 KB",
    "created_at": "2026-12-01T10:00:00+00:00", "app_version": "1.4.0", "include_env": True, "note": "",
    "sha256": "", "files": [],
}


class BackupRestorePageTests(RoutesHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.start_restore = MagicMock(return_value={"ok": True, "status": {"state": "running"}})
        for target, value in (
            ("app.api.backup_pages.get_backup_path", lambda backup_id: Path("/backups/x.zip") if backup_id == SAVED["id"] else None),
            ("app.api.backup_pages.start_restore_async", self.start_restore),
            ("app.api.backup_pages.detect_server_ip", lambda: "203.0.113.5"),
            ("app.services.backup.list_backups", lambda: [dict(SAVED)]),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _headers(self, **extra: str) -> dict[str, str]:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        return {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test", **extra}

    async def _restore(self, data: dict[str, str]) -> httpx.Response:
        return await self.client.post(
            f"/backup/restore/{SAVED['id']}", data=data, headers=self._headers(accept="application/json"),
        )

    async def test_the_restore_check_reports_the_backup_and_what_blocks_it(self):
        report = Preflight(FACTS, [Check(OK, "نسخه سازگار"), Check(BLOCK, "نسخهٔ پنل قدیمی‌تر از بکاپ است", "x")], "dev")
        with patch("app.api.backup_pages.preflight", return_value=report) as run:
            response = await self.client.get(f"/backup/preflight/{SAVED['id']}", headers=self._headers())
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["can_restore"])
        self.assertEqual(body["update_channel"], "dev")
        self.assertEqual([c["level"] for c in body["checks"]], [OK, BLOCK])
        self.assertEqual(body["facts"]["public_host"], "panel.example.com")
        self.assertTrue(body["facts"]["created_at_label"])
        self.assertEqual(body["facts"]["size_label"], "۲.۰ کیلوبایت")
        self.assertEqual(run.call_args.args[0], Path("/backups/x.zip"))

    async def test_the_restore_check_of_an_unknown_or_traversing_id_finds_nothing(self):
        with patch("app.api.backup_pages.preflight") as run:
            for backup_id in ("missing", "..%2F..%2Fetc"):
                response = await self.client.get(f"/backup/preflight/{backup_id}", headers=self._headers())
                self.assertIn(response.status_code, {404}, backup_id)
        run.assert_not_called()

    async def test_a_restore_without_the_typed_word_does_not_start(self):
        for data in ({}, {"confirm": "1"}, {"confirm": "RESTORE"}, {"confirm_phrase": "restore"}, {"confirm_phrase": "ریستو"}):
            response = await self._restore(data)
            self.assertEqual(response.status_code, 400, data)
            self.assertIn("ریستور", response.json()["error"])
        self.start_restore.assert_not_called()

    async def test_a_restore_with_the_typed_word_starts_with_the_chosen_env_option(self):
        with patch("app.services.backup.resolve_stale_restore_status", return_value={"state": "idle"}), \
             patch("app.api.backup_pages.resolve_stale_restore_status", return_value={"state": "idle"}):
            response = await self._restore({"confirm_phrase": " ریستور ", "restore_env": "1"})
        self.assertEqual(response.status_code, 200, response.text)
        self.start_restore.assert_called_once()
        self.assertTrue(self.start_restore.call_args.kwargs["restore_env"])
        self.assertTrue(self.start_restore.call_args.kwargs["safety_backup"])

    async def test_an_upload_for_restore_returns_to_the_restore_section_with_its_check(self):
        saved = {"ok": True, "id": SAVED["id"], "filename": SAVED["filename"]}
        with patch("app.api.backup_pages.save_uploaded_backup_file", return_value=saved):
            response = await self.client.post(
                "/backup/upload", data={"then": "restore"}, files={"file": ("b.zip", b"PK" * 600, "application/zip")},
                headers=self._headers(),
            )
        self.assertEqual(response.status_code, 303)
        location = response.headers["location"]
        self.assertTrue(location.startswith("/settings?tab=backup&section=restore&check=20261201-100000&ok="), location)

    async def test_a_plain_upload_stays_in_the_backup_section(self):
        with patch("app.api.backup_pages.save_uploaded_backup_file", return_value={"ok": False, "error": "<b>bad</b>"}):
            response = await self.client.post(
                "/backup/upload", files={"file": ("b.zip", b"PK" * 600, "application/zip")}, headers=self._headers(),
            )
        self.assertTrue(response.headers["location"].startswith("/settings?tab=backup&err="))

    async def test_the_page_opens_on_the_backup_section_and_the_restore_section_has_the_check(self):
        with patch("app.services.backup.resolve_stale_restore_status", return_value={"state": "idle"}):
            backup = await self.client.get("/settings?tab=backup", headers=self._headers())
            restore = await self.client.get("/settings?tab=backup&section=restore", headers=self._headers())
        self.assertEqual(backup.status_code, 200)
        self.assertIn('id="backup-create-form"', backup.text)
        self.assertNotIn('id="modal-backup-restore"', backup.text)
        self.assertEqual(restore.status_code, 200)
        self.assertIn('id="modal-backup-restore"', restore.text)
        self.assertIn('data-backup-check="20261201-100000"', restore.text)
        self.assertIn('data-phrase="ریستور"', restore.text)
        self.assertNotIn('id="backup-create-form"', restore.text)

    async def test_a_running_restore_always_shows_the_restore_section(self):
        running = {"state": "running", "percent": 40, "step_key": "db", "message": "<i>db</i>"}
        with patch("app.services.backup.resolve_stale_restore_status", return_value=running):
            response = await self.client.get("/settings?tab=backup", headers=self._headers())
        self.assertIn('data-running="1"', response.text)
        self.assertIn('data-step-key="db"', response.text)
        self.assertNotIn("<i>db</i>", response.text)

    async def test_a_failed_restore_still_shows_the_stage_it_stopped_in(self):
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
            backup, DATA_DIR=Path(folder), RESTORE_STATUS_FILE=Path(folder) / "restore.json",
        ):
            for step in ("validate", "db", "rollback"):
                backup._set_restore_step(step)
            backup._finish_restore_error("دیسک پر است")
            response = await self.client.get("/settings?tab=backup", headers=self._headers())
        bar = response.text.split('id="backup-restore-fill"')[1].split("</div>")[0]
        self.assertEqual(re.findall(r'data-state="(\w+)"', bar), ["done", "done", "stop", "next", "next"])


del RoutesHarness
