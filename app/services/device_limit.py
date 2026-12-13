"""PasarGuard device (HWID) limits: the three states a user or plan can ask for.

PasarGuard gives ``hwid_limit`` three meanings: no value inherits the role or global
fallback, ``0`` turns the HWID check off for the user, and a positive number caps the
devices. Keeping them as one explicit value stops "empty" and "unlimited" from being
mixed up on the way to the panel.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from app.py_compat import StrEnum
from app.services.numbers import normalize_number_text, to_fa_digits

# PasarGuard sets no upper bound; anything above this is a typo, not a device count.
HWID_LIMIT_MAX = 100

_WHOLE_NUMBER = re.compile(r"^\d+(?:\.0+)?$")
INVALID_DEVICE_LIMIT_MSG = f"سقف دستگاه باید عددی صحیح بین ۰ تا {to_fa_digits(HWID_LIMIT_MAX)} باشد"


class HwidPolicy(StrEnum):
    PANEL = "panel"  # send nothing: the template, role or global setting decides
    LIMIT = "limit"  # exactly ``limit`` devices
    UNLIMITED = "unlimited"  # HWID check off for this user


@dataclass(frozen=True, slots=True)
class DeviceLimit:
    policy: HwidPolicy
    limit: int | None = None

    def __post_init__(self) -> None:
        # The upper bound is an input rule (see ``device_limit_from_count``); a value read
        # back from the panel may be larger and is still represented faithfully.
        if self.policy is HwidPolicy.LIMIT:
            if not _is_int(self.limit) or self.limit < 1:
                raise ValueError(INVALID_DEVICE_LIMIT_MSG)
        elif self.limit is not None:
            raise ValueError(INVALID_DEVICE_LIMIT_MSG)

    @property
    def panel_value(self) -> int | None:
        """The ``hwid_limit`` PasarGuard stores: ``None`` inherits, ``0`` is unlimited."""
        if self.policy is HwidPolicy.LIMIT:
            return self.limit
        if self.policy is HwidPolicy.UNLIMITED:
            return 0
        return None


PANEL_DEFAULT = DeviceLimit(HwidPolicy.PANEL)
UNLIMITED_DEVICES = DeviceLimit(HwidPolicy.UNLIMITED)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_valid_device_count(value: object) -> bool:
    """A real integer in ``0..HWID_LIMIT_MAX`` (``bool`` and floats are refused)."""
    return _is_int(value) and 0 <= value <= HWID_LIMIT_MAX


def device_limit_from_count(count: int) -> DeviceLimit:
    """``0`` → unlimited, ``n`` → a cap of ``n``."""
    if not is_valid_device_count(count):
        raise ValueError(INVALID_DEVICE_LIMIT_MSG)
    return UNLIMITED_DEVICES if count == 0 else DeviceLimit(HwidPolicy.LIMIT, count)


def parse_device_limit_text(raw: str | None) -> DeviceLimit:
    """Form text: empty → panel default, ``0`` → unlimited, ``n`` → cap (Persian digits allowed)."""
    text = normalize_number_text(raw)
    if not text:
        return PANEL_DEFAULT
    if not _WHOLE_NUMBER.match(text):
        raise ValueError(INVALID_DEVICE_LIMIT_MSG)
    return device_limit_from_count(int(float(text)))


def device_limit_from_panel(value: object) -> DeviceLimit:
    """Read a user's ``hwid_limit`` as PasarGuard returned it; never raises."""
    if value is None or isinstance(value, bool):
        return PANEL_DEFAULT
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return PANEL_DEFAULT
        value = int(value)
    if not isinstance(value, int) or value < 0:
        return PANEL_DEFAULT
    if value == 0:
        return UNLIMITED_DEVICES
    return DeviceLimit(HwidPolicy.LIMIT, value)


def device_limit_form_value(value: object) -> str:
    """Prefill text for a form field (round-trips through :func:`parse_device_limit_text`)."""
    limit = device_limit_from_panel(value)
    return "" if limit.policy is HwidPolicy.PANEL else str(limit.panel_value)


def device_limit_label(limit: DeviceLimit) -> str:
    """Persian label for display."""
    if limit.policy is HwidPolicy.UNLIMITED:
        return "نامحدود"
    if limit.policy is HwidPolicy.LIMIT:
        return f"{to_fa_digits(limit.limit)} دستگاه"
    return "پیش‌فرض پنل"


@dataclass(frozen=True, slots=True)
class DeviceLimitWrite:
    """What a modify request must carry to move a user to a requested device limit."""

    hwid_limit: int | None
    clear_hwid_limit: bool


def device_limit_edit(raw: str, current_value: object) -> DeviceLimitWrite | None:
    """Parse an edit form's device field against the user's current value.

    The field is prefilled with the current value, which may lie outside the range this
    panel writes (set elsewhere); leaving it untouched must not block the rest of the edit.
    """
    if normalize_number_text(raw) == device_limit_form_value(current_value):
        return None
    return device_limit_write(parse_device_limit_text(raw), current_value)


def device_limit_write(requested: DeviceLimit, current_value: object) -> DeviceLimitWrite | None:
    """``None`` when the user already has the requested limit (nothing to send).

    Sending an unchanged value is not harmless: PasarGuard re-checks the role bounds and
    the registered device count on every HWID write.
    """
    if device_limit_from_panel(current_value) == requested:
        return None
    if requested.policy is HwidPolicy.PANEL:
        return DeviceLimitWrite(hwid_limit=None, clear_hwid_limit=True)
    return DeviceLimitWrite(hwid_limit=requested.panel_value, clear_hwid_limit=False)
