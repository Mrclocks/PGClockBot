"""The configured WEB_SECRET, read again only when its sources change.

Every session check needs the secret. Reading ``.env`` and building the settings each time cost more than
the check itself. The secret is kept together with a fingerprint of its sources: the process environment
and the state of the ``.env`` file. A manual edit, a restored backup or a rotated secret changes the
fingerprint, so the next check reads everything again.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

ENV_KEY = "WEB_SECRET"
# File times are not exact: a file written this recently may change again without its time changing.
SETTLED_SECONDS = 2.0

Fingerprint = tuple[object, ...]


def _fingerprint(env_path: Path) -> tuple[Fingerprint, bool]:
    """(state of the secret's sources, whether the file is old enough to trust that state)."""
    process_value = os.environ.get(ENV_KEY)
    try:
        info = env_path.stat()
    except OSError:
        return (process_value, str(env_path)), True
    changed_at = max(info.st_mtime, info.st_ctime)
    settled = abs(time.time() - changed_at) > SETTLED_SECONDS
    state = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return (process_value, str(env_path), *state), settled


class WebSecretCache:
    def __init__(self) -> None:
        self._known: tuple[Fingerprint, str] | None = None

    def get(self, env_path: Path, read: Callable[[], str]) -> str:
        """The remembered secret, or ``read()`` when a source changed; an empty answer is never kept."""
        # Taken before reading, so a write during the read is noticed by the next call.
        fingerprint, settled = _fingerprint(env_path)
        known = self._known
        if known is not None and known[0] == fingerprint:
            return known[1]
        secret = read()
        self._known = (fingerprint, secret) if secret and settled else None
        return secret

    def clear(self) -> None:
        self._known = None


web_secret_cache = WebSecretCache()
