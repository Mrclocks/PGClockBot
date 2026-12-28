"""What the PasarGuard user edit form really changes.

The form is filled with rounded values (whole days left, gigabytes with two decimals), so writing
them back would move the expiry and the volume on every save. A field is written only when the
operator changed it: the form posts the text it was filled with next to the text it sends.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.formatting import data_limit_to_gb, hold_duration_from_info, is_on_hold_status, parse_expire, pg_expire_fields
from app.services.numbers import normalize_number_text, parse_float, parse_int

SECONDS_PER_DAY = 86400
BYTES_PER_GB = 1024**3

NOTE_MAX = 500  # PasarGuard's own bound
NOTE_TOO_LONG_MSG = "یادداشت باید حداکثر ۵۰۰ نویسه باشد"

MAX_DAYS = 36500
MAX_GB = 8_000_000_000  # the panel stores bytes in 64 bits

INVALID_VOLUME_MSG = "حجم نامعتبر است"
INVALID_DURATION_MSG = "مدت نامعتبر است"
HOLD_NEEDS_DURATION_MSG = (
    "این کاربر هنوز وصل نشده و پاسارگارد برای کاربر در انتظار اتصال مدت می‌خواهد؛ مدت را بیشتر از صفر وارد کنید."
)

IS_OFF = "این اشتراک غیرفعال است. اول فعالش کنید."
NOT_STARTED = "این اشتراک هنوز وصل نشده و زمانش شروع نشده است. برای تغییر مدت، «ویرایش» را بزنید."
NO_END = "این اشتراک پایان ندارد. برای صفر کردن مصرف، «ریست» را بزنید."


@dataclass(frozen=True, slots=True)
class QuotaEdit:
    """The volume and expiry to write; ``None`` leaves the part as it is, ``0`` makes it unlimited."""

    data_limit: int | None = None
    expire_ts: int | None = None

    @property
    def data_limit_changed(self) -> bool:
        return self.data_limit is not None

    @property
    def expire_changed(self) -> bool:
        return self.expire_ts is not None


def volume_prefill(user: Mapping[str, Any]) -> str:
    """The gigabytes the edit form starts with; empty for an unlimited user."""
    gb = data_limit_to_gb(user.get("data_limit"))
    return "" if gb is None else str(gb)


def days_prefill(user: Mapping[str, Any]) -> str:
    """The days the edit form starts with; empty when the user has no end date or has already expired.

    ``0`` in this field means «no expiry», so an expired user must not be shown as ``0``.
    """
    days = pg_expire_fields(dict(user))["days_left"]
    return str(days) if days else ""


def end_timestamp(user: Mapping[str, Any]) -> int:
    """When the user's time ends, in seconds; ``0`` without an end date."""
    end = parse_expire(user.get("expire") or user.get("expire_date"))
    return int(end.timestamp()) if end else 0


def renewal_refusal(user: Mapping[str, Any]) -> str:
    """Why this subscription has no period to renew, ``""`` when it has one."""
    status = str(user.get("status") or "").strip().lower()
    if status == "disabled" or user.get("is_disabled") or user.get("disabled"):
        return IS_OFF
    if is_on_hold_status(status):
        return NOT_STARTED
    return "" if end_timestamp(user) else NO_END


def _is_changed(form: Mapping[str, Any], name: str, prefill: str) -> bool:
    sent = normalize_number_text(str(form.get(name) or ""))
    original = form.get(f"{name}_was")
    return sent != normalize_number_text(prefill if original is None else str(original))


def volume_bytes(text: str) -> int:
    """The bytes of a typed number of gigabytes; empty and ``0`` are unlimited (0)."""
    try:
        gb = parse_float(text) if text.strip() else 0.0
    except ValueError:
        raise ValueError(INVALID_VOLUME_MSG) from None
    if not 0 <= gb <= MAX_GB:  # also refuses NaN
        raise ValueError(INVALID_VOLUME_MSG)
    return int(gb * BYTES_PER_GB)


def duration_days(text: str) -> int:
    """A typed number of days; empty and ``0`` mean no expiry (0)."""
    try:
        days = parse_int(text) if text.strip() else 0
    except (ValueError, OverflowError):
        raise ValueError(INVALID_DURATION_MSG) from None
    if not 0 <= days <= MAX_DAYS:
        raise ValueError(INVALID_DURATION_MSG)
    return days


def _edited_volume(form: Mapping[str, Any], user: Mapping[str, Any]) -> int | None:
    if not _is_changed(form, "data_limit_gb", volume_prefill(user)):
        return None
    return volume_bytes(str(form.get("data_limit_gb") or ""))


def _edited_expiry(form: Mapping[str, Any], user: Mapping[str, Any], now_ts: int) -> int | None:
    if not _is_changed(form, "duration_days", days_prefill(user)):
        return None
    days = duration_days(str(form.get("duration_days") or ""))
    if days == 0 and is_on_hold_status(user.get("status")):
        raise ValueError(HOLD_NEEDS_DURATION_MSG)
    return now_ts + days * SECONDS_PER_DAY if days else 0


def read_quota_edit(form: Mapping[str, Any], user: Mapping[str, Any], *, now_ts: int) -> QuotaEdit:
    """The volume and expiry an edit form changes for ``user``; raises ``ValueError`` with a Persian message."""
    return QuotaEdit(data_limit=_edited_volume(form, user), expire_ts=_edited_expiry(form, user, now_ts))


def billed_user(user: Mapping[str, Any], *, now_ts: int) -> dict[str, Any]:
    """The user as a time change is charged: a period that waits for the first connection counts from now.

    Without this an on-hold user reads as «no expiry», and adding days to it would cost nothing.
    """
    billed = dict(user)
    waiting = hold_duration_from_info(user) if is_on_hold_status(user.get("status")) else None
    if waiting:
        billed["expire"] = now_ts + waiting
    return billed


def edited_group_ids(chosen: list[int] | None, *, current: list[int], visible: set[int]) -> list[int] | None:
    """The groups to write, or ``None`` when the choice did not change.

    ``visible`` are the groups the form offered; a group the operator cannot see does not count as a change.
    """
    if chosen is None or set(chosen) == set(current) & visible:
        return None
    return chosen


def typed_note(form: Mapping[str, Any]) -> str:
    """The note as typed; a line break of a browser form counts as one character, as in the panel."""
    note = str(form.get("note") or "").replace("\r\n", "\n").strip()
    if len(note) > NOTE_MAX:
        raise ValueError(NOTE_TOO_LONG_MSG)
    return note


def edited_note(form: Mapping[str, Any], user: Mapping[str, Any]) -> dict[str, str]:
    """The part of a modify body for the note; empty when the form has no note or it did not change."""
    if "note" not in form:
        return {}
    note = typed_note(form)
    return {} if note == str(user.get("note") or "").strip() else {"note": note}


def edits_something(payload: Mapping[str, Any]) -> bool:
    """Whether a modify body changes anything; the user's own status sent back is not a change."""
    return bool(set(payload) - {"status"})
