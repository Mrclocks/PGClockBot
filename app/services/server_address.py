"""The server's own IP address for panel links, remembered so a page never waits for the lookup.

Finding the address asks a public service and can take several seconds, or its whole timeout on a server
that cannot reach it. The answer is kept and refreshed in the background once it is old; only the very
first caller of the process waits.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

# A server's public address rarely changes.
PUBLIC_ADDRESS_SECONDS = 600.0
# Only a local address was found (the public services did not answer): ask again soon.
LOCAL_ADDRESS_SECONDS = 60.0


def _is_public(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return False


class ServerAddress:
    """The last address found, with at most one lookup running at a time."""

    def __init__(self) -> None:
        self._state = threading.Lock()
        self._first_lookup = threading.Lock()
        self._address = ""
        self._good_until = 0.0
        self._refreshing = False

    def get(self, lookup: Callable[[], str]) -> str:
        """The known address at once, even when it is old; ``lookup`` blocks only while none is known."""
        with self._state:
            if self._address:
                refresh = time.monotonic() >= self._good_until and not self._refreshing
                self._refreshing = self._refreshing or refresh
                known = self._address
            else:
                known, refresh = "", False
        if refresh:
            threading.Thread(target=self._refresh, args=(lookup,), name="server-address", daemon=True).start()
        if known:
            return known
        with self._first_lookup:
            if not self._address:
                self._keep(lookup())
            return self._address

    def clear(self) -> None:
        with self._state:
            self._address, self._good_until = "", 0.0

    def _refresh(self, lookup: Callable[[], str]) -> None:
        try:
            self._keep(lookup())
        except Exception:  # noqa: BLE001 - last resort of a thread; the known address stays in use
            logger.warning("server address lookup failed", exc_info=True)
        finally:
            with self._state:
                self._refreshing = False

    def _keep(self, found: str) -> None:
        address = (found or "").strip()
        is_public = _is_public(address)
        with self._state:
            self._good_until = time.monotonic() + (PUBLIC_ADDRESS_SECONDS if is_public else LOCAL_ADDRESS_SECONDS)
            # One failed lookup must not turn a working public link into a local address.
            if address and (is_public or not _is_public(self._address)):
                self._address = address


server_address = ServerAddress()
