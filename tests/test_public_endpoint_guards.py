"""Limits on the payment return page, and the small files that hold secrets."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("WEB_SECRET", "x" * 48)

from app.services import return_limits, system_health, web_auth
from app.services.backup_env import prune_env_copies
from tests.test_update_owner_only import RoutesHarness

ROOT = Path(__file__).resolve().parents[1]


class ReturnLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        return_limits._calls.clear()
        self.now = 1000.0
        clock = patch.object(return_limits.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def test_repeats_for_one_payment_are_refused_and_other_customers_are_not(self) -> None:
        allowed = [return_limits.return_allowed("1.1.1.1", 7) for _ in range(return_limits.PER_SETTLEMENT + 3)]
        self.assertEqual(allowed.count(True), return_limits.PER_SETTLEMENT)
        self.assertTrue(return_limits.return_allowed("2.2.2.2", 7))
        self.assertTrue(return_limits.return_allowed("1.1.1.1", 8))
        self.now += return_limits.WINDOW_SECONDS
        self.assertTrue(return_limits.return_allowed("1.1.1.1", 7))

    def test_walking_through_payment_numbers_is_stopped(self) -> None:
        allowed = [return_limits.return_allowed("1.1.1.1", number) for number in range(1, 200)]
        self.assertEqual(allowed.count(True), return_limits.PER_ADDRESS)

    def test_the_memory_is_bounded(self) -> None:
        with patch.object(return_limits, "TRACKED_KEYS", 50):
            for number in range(300):
                return_limits.return_allowed(f"10.0.0.{number}", number)
        self.assertLessEqual(len(return_limits._calls), 51)


class ReturnPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        return_limits._calls.clear()

    async def test_a_large_body_is_refused_even_without_a_length(self) -> None:
        async def chunks():
            for _ in range(8):
                yield b"a" * 64 * 1024

        response = await self.client.post("/payments/settlement/psp/zarinpal/return/1", content=chunks())
        self.assertEqual(response.status_code, 413)

    async def test_a_form_return_is_still_read(self) -> None:
        seen = {}

        async def params(request):
            seen.update({key: value for key, value in (await request.form()).multi_items()})
            return seen

        with patch("app.api.settlement_pages._request_callback_params", params):
            response = await self.client.post("/payments/settlement/psp/paystar/return/1", data={"ref_num": "9"})
        self.assertEqual((response.status_code, seen), (404, {"ref_num": "9"}))

    async def test_a_flood_gets_a_wait_page(self) -> None:
        codes = [
            (await self.client.get("/payments/settlement/psp/zarinpal/return/1")).status_code
            for _ in range(return_limits.PER_SETTLEMENT + 1)
        ]
        self.assertEqual((set(codes[:-1]), codes[-1]), ({404}, 429))


class SecretFileTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_failed_write_keeps_the_previous_login(self) -> None:
        path = self.root / "web_admin.json"
        with patch.object(web_auth, "AUTH_FILE", path), patch.object(web_auth, "_ensure_data_dir"):
            web_auth.save_web_admin("boss", "a-good-password")
            before = path.read_text()
            with patch("app.services.backup_env.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    web_auth.save_web_admin("boss", "another-password")
        self.assertEqual(path.read_text(), before)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([item.name for item in self.root.iterdir()], ["web_admin.json"])

    def _copies(self) -> set[str]:
        for index in range(6):
            copy = self.root / f".env.bak.{index}"
            copy.write_text("SECRET=1")
            os.utime(copy, (index, index))
        (self.root / ".env").write_text("SECRET=2")
        return {".env", ".env.bak.3", ".env.bak.4", ".env.bak.5"}

    def test_only_the_newest_copies_of_the_env_file_stay(self) -> None:
        kept = self._copies()
        self.assertEqual(prune_env_copies(self.root), 3)
        self.assertEqual({item.name for item in self.root.iterdir()}, kept)

    def test_the_installer_keeps_three_private_copies(self) -> None:
        self._copies()
        script = (ROOT / "pgclock.sh").read_text(encoding="utf-8")
        body = script[script.index("copy_env_aside() {"):]
        subprocess.run(["bash", "-ec", body[:body.index("\n}\n") + 3] + "copy_env_aside"], cwd=self.root, check=True)
        copies = [item for item in self.root.iterdir() if item.name.startswith(".env.bak.")]
        self.assertEqual(len(copies), 3)
        self.assertEqual({item.stat().st_mode & 0o777 for item in copies}, {0o600})
        self.assertIn("SECRET=2", {item.read_text() for item in copies})


class VisitorAddressTests(unittest.TestCase):
    def test_a_proxy_that_hides_visitors_is_reported(self) -> None:
        cases = (
            (False, "8.8.8.8", "", system_health.OK), (False, "127.0.0.1", "", system_health.WARN),
            (False, "10.0.0.2", "8.8.8.8", system_health.WARN), (True, "127.0.0.1", "", system_health.WARN),
            (True, "127.0.0.1", "8.8.8.8", system_health.OK),
        )
        for trusted, peer, forwarded, tone in cases:
            with self.subTest(trusted=trusted, peer=peer, forwarded=forwarded), patch.object(
                system_health, "get_settings", return_value=SimpleNamespace(trust_proxy=trusted)
            ):
                self.assertEqual(system_health.check_visitor_address(peer, forwarded).tone, tone)


if __name__ == "__main__":
    unittest.main()
