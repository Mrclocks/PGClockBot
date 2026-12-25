"""Panel links never wait for the public-IP lookup once an address is known."""

from __future__ import annotations

import asyncio
import threading
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import resellers, server_address, setup_wizard
from app.services.server_address import ServerAddress

PUBLIC = "8.8.4.4"
OTHER_PUBLIC = "1.1.1.1"
LOCAL = "10.0.0.5"


def _wait_until(predicate, within: float = 2.0) -> None:
    deadline = time.monotonic() + within
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.005)


class ServerAddressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.address = ServerAddress()

    def _expire(self) -> None:
        self.address._good_until = 0.0

    def test_the_lookup_runs_once_for_many_links(self) -> None:
        lookup = MagicMock(return_value=PUBLIC)
        self.assertEqual({self.address.get(lookup) for _ in range(20)}, {PUBLIC})
        lookup.assert_called_once()

    def test_an_old_address_is_returned_at_once_and_refreshed_behind(self) -> None:
        self.address.get(lambda: PUBLIC)
        self._expire()
        answer = threading.Event()
        lookup = MagicMock(side_effect=lambda: answer.wait(5) and OTHER_PUBLIC)
        self.assertEqual([self.address.get(lookup) for _ in range(5)], [PUBLIC] * 5)
        answer.set()
        _wait_until(lambda: self.address.get(lookup) == OTHER_PUBLIC)
        lookup.assert_called_once()

    def test_a_failed_lookup_keeps_the_public_address(self) -> None:
        self.address.get(lambda: PUBLIC)
        for lookup in (MagicMock(return_value=LOCAL), MagicMock(side_effect=OSError("no network"))):
            self._expire()
            self.address.get(lookup)
            _wait_until(lambda: not self.address._refreshing)
            lookup.assert_called_once()
            self.assertEqual(self.address.get(lookup), PUBLIC)

    def test_a_local_address_is_replaced_once_the_public_one_is_found(self) -> None:
        self.assertEqual(self.address.get(lambda: LOCAL), LOCAL)
        self.assertLessEqual(self.address._good_until - time.monotonic(), server_address.LOCAL_ADDRESS_SECONDS)
        self._expire()
        self.address.get(lambda: PUBLIC)
        _wait_until(lambda: self.address.get(lambda: PUBLIC) == PUBLIC)

    def test_callers_that_arrive_together_share_the_first_lookup(self) -> None:
        lookup = MagicMock(side_effect=lambda: time.sleep(0.05) or PUBLIC)
        found: list[str] = []
        threads = [threading.Thread(target=lambda: found.append(self.address.get(lookup))) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(found, [PUBLIC] * 6)
        lookup.assert_called_once()


class PanelLinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_slow_first_lookup_does_not_stop_everyone_else(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        with (patch.object(setup_wizard, "detect_server_ip", side_effect=lambda: release.wait(5) and PUBLIC),
              patch("app.services.ssl_certs.https_is_active", return_value=False),
              patch("app.services.users.get_setting", AsyncMock(return_value=""))):
            link = asyncio.create_task(resellers.get_reseller_panel_base_url(MagicMock()))
            await asyncio.sleep(0.05)
            self.assertFalse(link.done())
            release.set()  # reached only because the event loop kept running
            self.assertTrue((await asyncio.wait_for(link, 2)).startswith(f"http://{PUBLIC}:"))
