"""How often one address may call the payment return page, which asks the provider on every call.

A customer's browser and the provider's own notices stay far below both limits. A refused call loses
nothing: the payment is looked up again by the settlement recovery job.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque

MAX_RETURN_BODY = 256 * 1024
WINDOW_SECONDS = 60.0
PER_SETTLEMENT = 12
# Generous, because behind a proxy that hides addresses all customers share one.
PER_ADDRESS = 120
TRACKED_KEYS = 5000

_calls: OrderedDict[tuple[str, int], deque[float]] = OrderedDict()


def _allow(key: tuple[str, int], limit: int, now: float) -> bool:
    calls = _calls.setdefault(key, deque())
    _calls.move_to_end(key)
    while calls and now - calls[0] >= WINDOW_SECONDS:
        calls.popleft()
    if len(calls) >= limit:
        return False
    calls.append(now)
    if len(_calls) > TRACKED_KEYS:
        _calls.popitem(last=False)
    return True


def return_allowed(address: str, settlement_id: int) -> bool:
    now = time.monotonic()
    return _allow((address, settlement_id), PER_SETTLEMENT, now) and _allow((address, 0), PER_ADDRESS, now)
