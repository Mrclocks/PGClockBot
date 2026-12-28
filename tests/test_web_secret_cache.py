"""The session secret is read from its sources once, and again as soon as one of them changes."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import get_settings
from app.services import setup_wizard
from app.services.web_secret_cache import WebSecretCache

OLD, NEW = "a" * 64, "b" * 64


class WebSecretCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.env_path = Path(directory.name) / ".env"
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("WEB_SECRET", None)
        self.reads = 0
        real_read = setup_wizard._read_env_file

        def counted() -> dict[str, str]:
            self.reads += 1
            return real_read()

        for name, value in (("ENV_PATH", self.env_path), ("web_secret_cache", WebSecretCache()),
                            ("_read_env_file", counted)):
            patcher = patch.object(setup_wizard, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # ctime cannot be set from a test; every file here counts as written long ago.
        settled = patch("app.services.web_secret_cache.SETTLED_SECONDS", -1.0)
        settled.start()
        self.addCleanup(settled.stop)

    def write(self, secret: str) -> None:
        self.env_path.write_text(f'WEB_SECRET="{secret}"\n', encoding="utf-8")

    def test_an_unchanged_file_is_read_once(self) -> None:
        self.write(OLD)
        self.assertEqual({setup_wizard.ensure_web_secret() for _ in range(50)}, {OLD})
        self.assertEqual(self.reads, 1)

    def test_a_manual_edit_is_seen_by_the_next_check(self) -> None:
        self.write(OLD)
        setup_wizard.ensure_web_secret()
        self.write(NEW)
        os.utime(self.env_path, ns=(1, 1))
        self.assertEqual(setup_wizard.ensure_web_secret(), NEW)

    def test_a_replaced_file_with_the_same_size_and_time_is_seen(self) -> None:
        self.write(OLD)
        before = self.env_path.stat()
        setup_wizard.ensure_web_secret()
        restored = self.env_path.with_name("restored")
        restored.write_text(f'WEB_SECRET="{NEW}"\n', encoding="utf-8")
        os.utime(restored, ns=(before.st_atime_ns, before.st_mtime_ns))
        restored.replace(self.env_path)
        self.assertEqual(setup_wizard.ensure_web_secret(), NEW)

    def test_a_secret_saved_by_the_panel_is_used_at_once(self) -> None:
        self.write(OLD)
        setup_wizard.ensure_web_secret()
        setup_wizard.update_env_keys({"WEB_SECRET": NEW})
        self.assertEqual(setup_wizard.ensure_web_secret(), NEW)

    def test_a_secret_in_the_process_environment_wins_as_soon_as_it_is_set(self) -> None:
        self.write(OLD)
        setup_wizard.ensure_web_secret()
        os.environ["WEB_SECRET"] = NEW
        self.assertEqual(setup_wizard.ensure_web_secret(), NEW)

    def test_an_edited_file_still_reloads_the_settings(self) -> None:
        self.write(OLD)
        setup_wizard.ensure_web_secret()
        before = get_settings()
        setup_wizard.ensure_web_secret()
        self.assertIs(get_settings(), before)
        self.write(NEW)
        setup_wizard.ensure_web_secret()
        self.assertIsNot(get_settings(), before)

    def test_a_file_written_a_moment_ago_is_not_trusted_yet(self) -> None:
        self.write(OLD)
        with patch("app.services.web_secret_cache.SETTLED_SECONDS", 60.0):
            setup_wizard.ensure_web_secret()
            setup_wizard.ensure_web_secret()
        self.assertEqual(self.reads, 2)


class EmptyAnswerTests(unittest.TestCase):
    def test_a_missing_secret_is_looked_for_every_time(self) -> None:
        cache, answers = WebSecretCache(), ["", OLD]
        missing = Path("/nonexistent/.env")
        self.assertEqual(cache.get(missing, lambda: answers.pop(0)), "")
        self.assertEqual(cache.get(missing, lambda: answers.pop(0)), OLD)
