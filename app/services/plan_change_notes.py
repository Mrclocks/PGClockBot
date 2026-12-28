"""How an order says that it changes a service's plan inside its period.

Such an order is a renewal order (``renew:<service id>``) with a way at the end of its note, so payment,
delivery, retry and refund treat it like every other renewal. This module only reads the note, so any
report or reward module can tell a plan change from a renewal without importing the order modules.
"""

from __future__ import annotations

WAY_DIFFERENCE = "difference"
WAY_FRESH = "fresh"
WAYS = (WAY_DIFFERENCE, WAY_FRESH)
# Terms written in this version are read only by code that knows them: an older release refuses the order
# instead of giving a whole new period for the price difference.
DIFFERENCE_TERMS_VERSION = 2
# For SQL reports: an order that adds to the running period instead of opening one.
DIFFERENCE_NOTE_PATTERN = f"renew:%:{WAY_DIFFERENCE}"
CHANGE_NOTE_PATTERNS = tuple(f"renew:%:{way}" for way in WAYS)
CHANGE_LABEL = "تغییر پلن"
# The button of a customer and of a representative.
CHANGE_BUTTON = f"🔁 {CHANGE_LABEL}"


def change_note(service_id: int, way: str) -> str:
    if way not in WAYS:
        raise ValueError("روش تغییر پلن نامعتبر است")
    return f"renew:{int(service_id)}:{way}"


def change_way(note: str | None) -> str | None:
    """The way of a plan change order; None for every other order."""
    text = (note or "").strip()
    if not text.startswith("renew:"):
        return None
    way = text.rsplit(":", 1)[-1]
    return way if way in WAYS else None


def is_plan_change(note: str | None) -> bool:
    return change_way(note) is not None


def renewal_label(note: str | None, *, renewal: str) -> str:
    """``renewal``, the screen's own word for a renewal, unless the order is a plan change."""
    return CHANGE_LABEL if is_plan_change(note) else renewal
