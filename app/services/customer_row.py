"""What one customer's row says in the panel: a second line and one value at its end.

Every list of customers reads the same: the name, one line about the service that needs attention first, and how
much time that service has left. The normal state is never written; a problem is one coloured word, and what sets a
person apart (blocked, a risk tag, low trust, a demo account, another role) always leads the second line.
Everything comes from the local database: a figure the panel has not reported is left out, never shown as zero.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Literal

from app.db.models import BotUser, UserService
from app.services.bot_admins import role_badge
from app.services.color_tags import DEFAULT_COLOR_TAG, ColorTag
from app.services.customer_trust import LEVEL_RISKY, Trust
from app.services.date_display import format_date, format_moment
from app.services.formatting import format_bytes_parts
from app.services.numbers import to_fa_digits
from app.services.service_activity import FRESH_FOR
from app.services.service_volume import ServiceVolume, service_volume
from app.services.users_ops import ServiceSummary, UserOpsRow

Tone = Literal["", "muted", "warn", "danger"]

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NO_SERVICE = "بدون سرویس"
ENDED = "تمام شده"
VOLUME_ENDED = "حجم تمام شد"
SWITCHED_OFF = "خاموش"
CANCELLED = "لغو شده"
NOT_STARTED = "شروع نشده"
NO_END = "بدون پایان"
UNKNOWN = "نامعلوم"
_CUSTOMER_ROLE = "کاربر"
_TAG_TONES: dict[str, Tone] = {"yellow": "warn", "orange": "warn", "red": "danger"}


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    tone: Tone = ""


@dataclass(frozen=True, slots=True)
class ServiceLine:
    """One service in words: how long it has left (number and unit apart) and how much volume."""

    amount: str
    unit: str
    tone: Tone
    detail: Word
    # The volume alone, for the volume column of a wide table.
    volume: Word
    is_live: bool

    @property
    def time_text(self) -> str:
        return f"{self.amount} {self.unit}".strip()


@dataclass(frozen=True, slots=True)
class CustomerRow:
    marks: list[Word] = field(default_factory=list)
    service_count: int = 0
    line: ServiceLine = field(
        default_factory=lambda: ServiceLine("", NO_SERVICE, "muted", Word(""), Word(""), is_live=False)
    )

    @property
    def lead(self) -> str:
        """«۳ سرویس» before the line of a customer who has several."""
        return to_fa_digits(f"{self.service_count} سرویس") if self.service_count > 1 else ""

    @property
    def more_marks(self) -> str:
        """«+۱» when more than the one mark the row has room for is set; the card names them all."""
        return to_fa_digits(f"+{len(self.marks) - 1}") if len(self.marks) > 1 else ""


def person_marks(
    user: BotUser, *, tag: ColorTag | None = None, trust: Trust | None = None, is_held: bool = False
) -> list[Word]:
    """What sets a person apart, the most important first; an ordinary customer has none."""
    marks: list[Word] = []
    if user.is_blocked:
        marks.append(Word("مسدود", "danger"))
    if is_held:
        marks.append(Word("غیرفعال", "danger"))
    if tag is not None and tag.key != DEFAULT_COLOR_TAG:
        marks.append(Word(tag.title_fa, _TAG_TONES.get(tag.key, "warn")))
    if trust is not None and trust.is_low:
        marks.append(Word("اعتماد پایین", "danger" if trust.level == LEVEL_RISKY else "warn"))
    role = role_badge(user).label
    if role != _CUSTOMER_ROLE:
        marks.append(Word(role))
    if user.is_demo:
        marks.append(Word("دمو"))
    return marks


def _size(num: int) -> tuple[str, str]:
    amount, unit = format_bytes_parts(num)
    return to_fa_digits(amount).replace(".", "٫"), unit


def _volume_words(volume: ServiceVolume, tone: Tone) -> tuple[Word, Word]:
    """The second line («۸ گیگ مانده از ۳۰») and the volume column («۸ گیگ») of a service."""
    if volume.is_unlimited:
        return Word("حجم نامحدود"), Word("نامحدود", "muted")
    if volume.total is None:
        return Word(""), Word("")
    total, total_unit = _size(volume.total)
    if volume.left is None:
        text = f"{total} {total_unit}"
        return Word(f"{text}؛ رو به پایان" if tone else text, tone), Word(text, tone)
    left, left_unit = _size(volume.left)
    # «۲ گیگ مانده از ۳۰»: the unit is said once when both are the same.
    of_total = total if total_unit == left_unit else f"{total} {total_unit}"
    return Word(f"{left} {left_unit} مانده از {of_total}", tone), Word(f"{left} {left_unit}", tone)


def _time_left(expires_at: datetime, now: datetime) -> tuple[str, str]:
    left = expires_at - now
    if left < HOUR:
        return "", to_fa_digits("کمتر از 1 ساعت")
    if left < DAY:
        return to_fa_digits(left // HOUR), "ساعت"
    # A started day counts, as in the «نزدیک پایان» filter.
    return to_fa_digits(-(-left // DAY)), "روز"


def _ended_line(end: str, tone: Tone, detail: str, summary: ServiceSummary) -> ServiceLine:
    return ServiceLine("", end, tone, Word(detail or summary.plan_name), Word(""), is_live=False)


def service_line(service: UserService, summary: ServiceSummary, *, now: datetime) -> ServiceLine:
    """How one service reads, from what the panel last reported about it."""
    status = (service.quota_status or "").strip().lower()
    expires_at = summary.expires_at
    if service.is_cancelled:
        return _ended_line(CANCELLED, "muted", "", summary)
    if status == "limited":
        return _ended_line(ENDED, "danger", VOLUME_ENDED, summary)
    if expires_at is not None and expires_at <= now and status != "on_hold":
        moment = to_fa_digits(format_moment(expires_at, now=now))
        return _ended_line(ENDED, "danger", f"از {moment}", summary)
    if status == "expired":
        return _ended_line(ENDED, "danger", "", summary)

    volume = service_volume(service, now=now, fresh_for=FRESH_FOR)
    detail, column = _volume_words(volume, "warn" if summary.low_volume else "")
    if not detail.text:
        detail = Word(summary.plan_name or UNKNOWN)
    if status == "disabled":
        return ServiceLine("", SWITCHED_OFF, "danger", detail, column, is_live=False)
    amount, unit, tone = "", UNKNOWN, "muted"
    if status == "on_hold":
        unit = NOT_STARTED
    elif expires_at is not None:
        amount, unit = _time_left(expires_at, now)
        tone = "warn" if summary.expiring else ""
    elif service.quota_synced_at is not None:
        unit = NO_END
    return ServiceLine(amount, unit, tone, detail, column, is_live=True)


def service_lines(row: UserOpsRow, *, now: datetime) -> list[ServiceLine]:
    """Every service of the row in words, in the row's own order: alerted first, then the soonest end."""
    by_id = {int(service.id): service for service in row.records}
    return [service_line(by_id[summary.id], summary, now=now) for summary in row.services]


def customer_row(row: UserOpsRow, *, marks: list[Word], now: datetime | None = None) -> CustomerRow:
    """The row of one customer, about the live service that needs attention first; an ended one only when none is live."""
    if row.services:
        lines = service_lines(row, now=now or datetime.now(timezone.utc))
        return CustomerRow(marks, len(lines), min(lines, key=lambda line: not line.is_live))
    joined = row.user.created_at
    since = Word(to_fa_digits(f"عضو از {format_date(joined)}") if joined else "")
    return CustomerRow(marks, 0, ServiceLine("", NO_SERVICE, "muted", since, Word(""), is_live=False))
