"""A backup leaves the server only encrypted, and opens again only with the same passphrase."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import backup, backup_export, backup_telegram
from app.services.backup_crypto import (
    CHUNK_BYTES,
    BackupPassphraseError,
    decrypt_file,
    encrypt_file,
    is_encrypted,
)
from app.services.backup_export import PassphraseMissing, exported
from app.services.backup_settings import PASSPHRASE_KEY, normalize_backup_payload
from app.services.users import _SETTINGS_CACHE, get_setting, set_setting
from tests.postgres_support import PostgresTestCase

PASSPHRASE = "رمز خیلی محکم"


class FileCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def sealed(self, content: bytes) -> Path:
        plain, sealed = self.dir / "a.zip", self.dir / "a.zip.enc"
        plain.write_bytes(content)
        encrypt_file(plain, sealed, PASSPHRASE)
        return sealed

    def refused(self, sealed: Path, passphrase: str = PASSPHRASE) -> None:
        out = self.dir / "out.zip"
        with self.assertRaises(BackupPassphraseError):
            decrypt_file(sealed, out, passphrase)
        self.assertFalse(out.exists(), "nothing half-opened is left behind")


class EncryptionTests(FileCase):
    def test_any_size_comes_back_the_same(self) -> None:
        for size in (0, 1, CHUNK_BYTES - 1, CHUNK_BYTES, CHUNK_BYTES + 1, 2 * CHUNK_BYTES):
            with self.subTest(size=size):
                content = bytes(range(256)) * (size // 256) + b"x" * (size % 256)
                sealed = self.sealed(content)
                self.assertTrue(is_encrypted(sealed))
                decrypt_file(sealed, self.dir / "out.zip", PASSPHRASE)
                self.assertEqual((self.dir / "out.zip").read_bytes(), content)
                self.assertEqual(sealed.stat().st_mode & 0o777, 0o600)

    def test_a_wrong_or_missing_passphrase_is_refused(self) -> None:
        sealed = self.sealed(b"secret-content" * 100)
        self.assertNotIn(b"secret-content", sealed.read_bytes())
        self.refused(sealed, "another passphrase")
        self.refused(sealed, "")

    def test_a_cut_changed_or_reordered_file_is_refused(self) -> None:
        sealed = self.sealed(b"a" * CHUNK_BYTES + b"b" * CHUNK_BYTES + b"tail")
        raw = sealed.read_bytes()
        header, step = 14 + 16 + 8, CHUNK_BYTES + 16
        first, second, rest = raw[header:header + step], raw[header + step:header + 2 * step], raw[header + 2 * step:]
        for name, broken in {
            "cut at a chunk": raw[:header + 2 * step], "cut inside": raw[:-3], "changed": raw[:-1] + bytes([raw[-1] ^ 1]),
            "reordered": raw[:header] + second + first + rest, "only the header": raw[:20],
        }.items():
            with self.subTest(name):
                sealed.write_bytes(broken)
                self.refused(sealed)


class UploadTests(FileCase):
    def upload(self, *passphrases: str) -> dict:
        received = self.dir / "in.part"
        received.write_bytes(self.sealed(b"PK" + b"z" * 200).read_bytes())
        with patch.object(backup, "BACKUP_DIR", self.dir / "backups"), \
                patch.object(backup, "validate_backup_archive", side_effect=self.validated):
            return backup.save_uploaded_backup_file(received, passphrases=passphrases)

    def validated(self, path: Path):
        self.seen = path.read_bytes()
        return True, "ok", {"app_version": "1"}

    def test_the_first_fitting_passphrase_opens_the_upload(self) -> None:
        self.assertTrue(self.upload("", "wrong one", PASSPHRASE)["ok"])
        self.assertEqual(self.seen, b"PK" + b"z" * 200)

    def test_an_upload_no_passphrase_opens_is_not_kept(self) -> None:
        for passphrases in ((), ("wrong one",)):
            result = self.upload(*passphrases)
            self.assertFalse(result["ok"])
            self.assertTrue(result["needs_passphrase"])
        self.assertEqual(list(self.dir.glob("backups/*.zip")) + list(self.dir.glob("*.part*")), [])


class ExportTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        _SETTINGS_CACHE.clear()
        self.addCleanup(_SETTINGS_CACHE.clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.archive = self.dir / "pgclock-backup-1.zip"
        self.archive.write_bytes(b"plain archive")
        places = patch.object(backup, "BACKUP_DIR", self.dir)
        places.start()
        self.addCleanup(places.stop)

    async def save_passphrase(self, session) -> None:
        payload = {PASSPHRASE_KEY: PASSPHRASE}
        self.assertIsNone(normalize_backup_payload(payload))
        self.assertNotIn(PASSPHRASE, payload[PASSPHRASE_KEY], "the passphrase is stored encrypted")
        await set_setting(session, PASSPHRASE_KEY, payload[PASSPHRASE_KEY])
        await session.commit()

    async def test_the_copy_is_encrypted_and_removed_after_use(self) -> None:
        async with self.Session() as session:
            await self.save_passphrase(session)
            async with exported(session, self.archive) as sealed:
                self.assertTrue(is_encrypted(sealed))
                self.assertEqual(sealed.name, "pgclock-backup-1.zip.enc")
                decrypt_file(sealed, self.dir / "back", PASSPHRASE)
                self.assertEqual((self.dir / "back").read_bytes(), b"plain archive")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["back", "pgclock-backup-1.zip"])

    async def test_without_a_passphrase_nothing_leaves_the_server(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(PassphraseMissing):
                await backup_export.build_export(session, self.archive)
            await set_setting(session, backup_telegram.ENABLED_KEY, "1")
            send_file, send_text = AsyncMock(), AsyncMock(return_value=1)
            with patch.object(backup_telegram, "resolve_destination", AsyncMock()), \
                    patch.object(backup_telegram, "_send_file", send_file), \
                    patch.object(backup_telegram, "_send_text", send_text):
                sent = await backup_telegram.send_backup(session, self.archive, include_env=False, caption="c")
            self.assertEqual(sent, "skipped")
            send_file.assert_not_awaited()
            self.assertIn("رمز بکاپ", send_text.await_args.args[1])
            self.assertIn("رمز بکاپ", await get_setting(session, backup_telegram.STATUS_KEY, ""))

    async def test_telegram_receives_the_encrypted_file(self) -> None:
        async with self.Session() as session:
            await self.save_passphrase(session)
            await set_setting(session, backup_telegram.ENABLED_KEY, "1")
            seen: list[bool] = []

            async def send_file(_destination, path: Path, _caption: str) -> int:
                seen.append(is_encrypted(path))
                return 1

            with patch.object(backup_telegram, "resolve_destination", AsyncMock()), \
                    patch.object(backup_telegram, "_send_file", send_file):
                sent = await backup_telegram.send_backup(session, self.archive, include_env=False, caption="c")
        self.assertEqual((sent, seen), ("ok", [True]))

    async def test_a_short_passphrase_is_refused(self) -> None:
        self.assertIn("۱۰", normalize_backup_payload({PASSPHRASE_KEY: "short"}) or "")


class BotPassphraseTests(unittest.IsolatedAsyncioTestCase):
    async def _upload(self, result: dict, *, text: str | None = None) -> tuple:
        from app.bot.handlers import admin_backup

        message, state = MagicMock(), AsyncMock()
        message.answer = AsyncMock()
        message.text = text
        message.document = SimpleNamespace(file_id="F", file_name="b.zip.enc", file_size=10)
        state.get_data.return_value = {"upload_file_id": "F", "upload_name": "b.zip.enc"}
        with (
            patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)),
            patch.object(admin_backup, "_is_admin", return_value=True),
            patch.object(admin_backup, "saved_passphrase", AsyncMock(return_value="saved")),
            patch.object(admin_backup, "_download_upload_bytes", AsyncMock(return_value=b"x")),
            patch.object(admin_backup, "save_uploaded_backup", return_value=result) as save,
            patch("app.bot.nav_input.ask_text", AsyncMock()) as ask,
            patch("app.bot.nav_input.delete_user_message", AsyncMock()) as delete,
        ):
            handler = admin_backup.backup_upload_passphrase if text else admin_backup.backup_upload_file
            await handler(message, session=AsyncMock(), db_user=SimpleNamespace(id=1), state=state)
        return save, ask, delete, state

    async def test_an_upload_the_saved_passphrase_cannot_open_asks_for_its_own(self) -> None:
        save, ask, _, _ = await self._upload({"ok": False, "needs_passphrase": True, "error": "رمز لازم است"})
        self.assertEqual(save.call_args.kwargs["passphrases"], ("saved",))
        ask.assert_awaited_once()

    async def test_the_typed_passphrase_is_deleted_from_the_chat_and_never_stored(self) -> None:
        save, _, delete, state = await self._upload({"ok": True, "id": "i", "filename": "b.zip"}, text="typed secret phrase")
        self.assertEqual(save.call_args.kwargs["passphrases"], ("typed secret phrase",))
        delete.assert_awaited_once()
        self.assertNotIn("typed secret phrase", str(state.mock_calls))


if __name__ == "__main__":
    unittest.main()
