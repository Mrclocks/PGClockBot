"""Setting keys and bounds of the trial quota; imports no other module so the settings catalog can read them."""

from __future__ import annotations

from collections.abc import MutableMapping

LIMIT_KEY = "trial_limit_per_user"
INTERVAL_KEY = "trial_interval_days"
LIMIT_BOUNDS = (1, 10)
# At least a day, so a higher limit never means several trials in a row.
INTERVAL_BOUNDS = (1, 365)
DEFAULT_LIMIT = 1
DEFAULT_INTERVAL_DAYS = 30


def bounded_number(raw: object, bounds: tuple[int, int], default: int) -> int:
    """A stored or submitted number inside its bounds; the default when it is not a whole number."""
    text = str(raw if raw is not None else "").strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 6:
        return default
    return max(bounds[0], min(int(text), bounds[1]))


def normalize_trial_quota_form(payload: MutableMapping[str, str]) -> None:
    """Keep a submitted settings form's trial numbers inside their bounds, in place."""
    for key, bounds, default in (
        (LIMIT_KEY, LIMIT_BOUNDS, DEFAULT_LIMIT),
        (INTERVAL_KEY, INTERVAL_BOUNDS, DEFAULT_INTERVAL_DAYS),
    ):
        if key in payload:
            payload[key] = str(bounded_number(payload[key], bounds, default))
