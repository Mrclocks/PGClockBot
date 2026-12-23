"""One day or volume change at a time per service, whichever screen it comes from.

The panel takes absolute values, so two changes that both read the old ones would lose the first.
"""

from __future__ import annotations

import asyncio
import weakref

# Locks live only while a change holds them, so the map does not grow with services.
# They guard one process: the bots and the panel run in the app process today. Running them in
# several processes would need a database claim on the service instead.
_service_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


def service_adjust_lock(service_id: int) -> asyncio.Lock:
    lock = _service_locks.get(int(service_id))
    if lock is None:
        lock = asyncio.Lock()
        _service_locks[int(service_id)] = lock
    return lock
