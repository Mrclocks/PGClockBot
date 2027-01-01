"""What a source bot holds, in one shape for every supported bot, plus the value parsers its readers share."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from typing import Any

from app.services.jalali_date import DISPLAY_ZONE
from app.services.numbers import normalize_digits, normalize_number_text, to_fa_digits

MAX_MONEY = 2**31 - 1
MAX_TELEGRAM_ID = 2**52
BOT_TOKEN = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,50}")
_FIRST_PLAUSIBLE_YEAR = 2015
_MILLISECONDS = 10**11
_DATE = re.compile(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?")
_EMPTY = frozenset({"", "none", "null", "0"})


@dataclass(slots=True)
class SourceUser:
    telegram_id: int
    username: str | None = None
    full_name: str | None = None
    phone: str | None = None
    balance: int = 0
    is_blocked: bool = False
    block_reason: str | None = None
    referrer_id: int | None = None
    joined_at: datetime | None = None
    trial_used: bool = False
    # Telegram id of the representative whose own bot the person came from; None = the main bot.
    shop_owner_id: int | None = None


@dataclass(slots=True)
class SourceService:
    ref: str
    owner_id: int
    username: str
    panel_code: str
    panel_user_id: int | None = None
    product_name: str = ""
    # The plan's own code, when the old bot keeps it; "" = the plan is found by name and terms.
    plan_code: str = ""
    # What was sold, to tell plans of one name apart; None = the old bot does not say, 0 = unlimited.
    volume_gb: float | None = None
    duration_days: int | None = None
    price: int | None = None
    created_at: datetime | None = None
    shop_owner_id: int | None = None
    is_trial: bool = False
    # The source bot marked it as removed or refunded, so it is not expected on the panel.
    is_removed: bool = False
    # Its id in the old bot's own subscription links; "" = that bot has none.
    link_id: str = ""


@dataclass(slots=True)
class SourceOrder:
    ref: str
    kind: str  # purchase | renewal | addon | unpriced (a purchase whose price nobody kept)
    owner_id: int
    amount: int
    at: datetime | None
    service_ref: str | None = None
    product_name: str = ""
    # The plan this very order bought; "" = the plan of its service.
    plan_code: str = ""
    shop_owner_id: int | None = None
    is_refunded: bool = False


@dataclass(slots=True)
class SourceTopup:
    ref: str
    owner_id: int
    amount: int
    at: datetime | None
    method: str  # a value of PaymentMethod
    shop_owner_id: int | None = None


@dataclass(slots=True)
class SourcePlan:
    code: str
    name: str
    price: int
    duration_days: int
    data_limit_gb: float | None
    group_ids: list[int] = field(default_factory=list)
    panel_codes: frozenset[str] | None = None  # None = sold on every panel
    categories: tuple[str, ...] = ()
    device_limit: int = 0  # devices the panel lets connect (HWID); 0 = the old bot set none
    is_active: bool = True
    # Why a plan the old bot sold must stay off here; empty = nothing special.
    off_reason: str = ""
    is_for_representatives: bool = False
    resets_volume: bool = False


@dataclass(slots=True)
class SourcePanel:
    code: str
    name: str
    url: str
    kind: str  # the panel software in lower case; "" = the old bot does not say
    group_ids: list[int] = field(default_factory=list)
    # The old bot gave customers a link on its own domain instead of the panel's.
    has_bot_links: bool = False


@dataclass(slots=True)
class SourceRepresentative:
    telegram_id: int
    label: str
    credit_limit: int = 0
    gb_price: int = 0
    bot_username: str | None = None
    # Sign-in of that bot; connected again once the owner approved the representative. Never logged or shown.
    bot_token: str = field(default="", repr=False)
    expires_at: datetime | None = None
    # Why the owner should look before approving (suspended, expired, …); empty = nothing special.
    hold_reason: str = ""
    # Its bot's wallets are kept in files, and the export did not have them.
    lacks_wallets: bool = False
    # Wallets of the customers of the representative's own bot: Telegram id -> balance.
    shop_balances: dict[int, int] = field(default_factory=dict)
    # Panel users the representative made for people the bot does not know: (panel code, panel user id).
    panel_users: list[tuple[str, int]] = field(default_factory=list)
    # PasarGuard admins the representative already has.
    panel_admins: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SourceCode:
    code: str
    kind: str  # wallet | discount
    amount: int = 0
    percent: int = 0
    max_uses: int | None = None
    used_count: int = 0
    expires_at: datetime | None = None
    first_purchase_only: bool = False
    max_uses_per_user: int | None = None
    purchase_types: frozenset[str] = frozenset()  # keys of gift_codes.PURCHASE_TYPES; empty = all
    # What a discount is limited to; None = no such limit.
    plan_codes: frozenset[str] | None = None
    panel_codes: frozenset[str] | None = None
    categories: frozenset[str] | None = None
    # Who used it and when, one entry per use.
    uses: list[tuple[int, datetime | None]] = field(default_factory=list)


@dataclass(slots=True)
class SourceCard:
    number: str
    holder: str


@dataclass(slots=True)
class Issue:
    """One thing that did not move by itself; a row of the downloadable report.

    ``count`` is how many rows of the old bot it stands for.
    """

    kind: str
    subject: str
    detail: str
    count: int = 1


@dataclass(slots=True)
class SourceData:
    kind: str
    users: dict[int, SourceUser] = field(default_factory=dict)
    services: list[SourceService] = field(default_factory=list)
    orders: list[SourceOrder] = field(default_factory=list)
    topups: list[SourceTopup] = field(default_factory=list)
    plans: list[SourcePlan] = field(default_factory=list)
    panels: list[SourcePanel] = field(default_factory=list)
    representatives: dict[int, SourceRepresentative] = field(default_factory=dict)
    codes: list[SourceCode] = field(default_factory=list)
    cards: list[SourceCard] = field(default_factory=list)
    link_domain: str = ""  # where the old bot's own subscription links open
    issues: list[Issue] = field(default_factory=list)
    _left_out: Counter[tuple[str, str]] = field(default_factory=Counter)

    def report(self, kind: str, subject: object, detail: str) -> None:
        self.issues.append(Issue(kind, str(subject), detail))

    def report_many(self, kind: str, count: int, detail: str) -> None:
        """One line for ``count`` rows of the same sort; nothing for zero."""
        if count > 0:
            self.issues.append(Issue(kind, str(count), detail, count))

    def leave_out(self, kind: str, detail: str) -> None:
        """Count a row that does not move, so no row disappears without a word; ``report_left_out`` lists the sums."""
        self._left_out[(kind, detail)] += 1

    def report_left_out(self) -> None:
        for (kind, detail), count in self._left_out.items():
            self.report_many(kind, count, detail)
        self._left_out.clear()


def clean(raw: object, *, limit: int = 255) -> str:
    """Trimmed text without control characters; the source bots write «none» for empty."""
    text = "".join(ch for ch in str(raw if raw is not None else "") if ch.isprintable()).strip()
    return "" if text.lower() in {"none", "null"} else text[:limit]


def telegram_id(raw: object) -> int | None:
    text = normalize_digits(str(raw if raw is not None else ""))
    if not text.isdecimal():
        return None
    value = int(text) if len(text) <= 20 else 0
    return value if 0 < value <= MAX_TELEGRAM_ID else None


def number(raw: object) -> float | None:
    """A finite number, or None when the text is not one."""
    try:
        value = float(normalize_number_text(str(raw if raw is not None else "")))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def whole(raw: object, default: int = 0) -> int:
    value = number(raw)
    return int(value) if value is not None else default


def paid_amount(raw: object) -> int:
    """A past price: kept inside the money column, never negative."""
    return max(0, min(whole(raw), MAX_MONEY))


def toman(amount: int) -> str:
    """An amount for the report; the isolates keep a minus sign beside its number in Persian text."""
    return f"\u2066{to_fa_digits(f'{amount:,}')}\u2069 تومان"


def plan_title(gigabytes: float | None, days: int) -> str:
    """A name for a plan the old bot kept without one."""
    volume = f"{to_fa_digits(f'{gigabytes:g}')} گیگ" if gigabytes else "نامحدود"
    return f"{volume} {to_fa_digits(days)} روزه" if days else volume


def moment(raw: object, *, zone: tzinfo = DISPLAY_ZONE) -> datetime | None:
    """A unix time or a «Y/m/d H:i:s» text in ``zone`` as UTC; None when missing or implausible."""
    text = clean(raw)
    if text.lower() in _EMPTY:
        return None
    parsed = _date_text(text, zone)
    if parsed is None:
        stamp = number(text)
        if stamp is None:
            return None
        try:
            parsed = datetime.fromtimestamp(stamp / 1000 if stamp > _MILLISECONDS else stamp, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    return parsed if _FIRST_PLAUSIBLE_YEAR <= parsed.year <= datetime.now(timezone.utc).year + 20 else None


def past_moment(raw: object, *, zone: tzinfo = DISPLAY_ZONE) -> datetime | None:
    parsed = moment(raw, zone=zone)
    return parsed if parsed is not None and parsed <= datetime.now(timezone.utc) else None


def _date_text(text: str, zone: tzinfo) -> datetime | None:
    found = _DATE.match(text)
    if found is None:
        return None
    try:
        return datetime(*(int(part or 0) for part in found.groups()), tzinfo=zone).astimezone(timezone.utc)
    except ValueError:
        return None


def json_value(raw: object) -> Any:
    """Parsed JSON, or None when the text is not JSON."""
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw or ""))
    except (ValueError, RecursionError):
        return None


def json_object(raw: object) -> dict[str, Any]:
    value = json_value(raw)
    return value if isinstance(value, dict) else {}


def comma_list(raw: object) -> tuple[str, ...]:
    """The distinct texts of a comma-separated column, in order."""
    parts = (clean(part) for part in clean(raw, limit=2000).split(","))
    return tuple(dict.fromkeys(part for part in parts if part))


def group_ids(raw: object) -> list[int]:
    """Panel group ids out of a JSON list (numbers or number texts) or a comma-separated text."""
    value = json_value(raw)
    items: Iterable[object] = value if isinstance(value, list) else str(raw or "").strip("[]{} ").split(",")
    found = {int(text) for item in items if (text := str(item).strip()).isdecimal() and len(text) < 10}
    return sorted(found - {0})


def pick(row: Mapping[str, str | None], *names: str) -> str | None:
    """The first of the columns that has a value; column names differ between releases."""
    for name in names:
        value = row.get(name)
        if value is not None and value != "":
            return value
    return None
