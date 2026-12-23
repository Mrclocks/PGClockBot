"""Read the facts of a bank deposit from text: a receipt shared as text, or the bank's SMS.

Only what is clearly labelled is returned; a field that is missing or ambiguous stays empty for the person to
fill in. Nothing here proves that money arrived.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.services.date_display import format_date
from app.services.jalali_date import DISPLAY_ZONE, gregorian_to_jalali
from app.services.numbers import normalize_digits, to_fa_digits

TEXT_MAX = 4000
AMOUNT_MAX = 2_000_000_000
TRACKING_MIN, TRACKING_MAX = 4, 40
# A deposit older than this is a typing mistake or a very old receipt.
OLDEST_DAYS = 3 * 366
RIAL_PER_TOMAN = 10
JALALI_YEARS = range(1390, 1500)

AMOUNT_INVALID = f"مبلغ باید یک عدد صحیح بین ۱ و {to_fa_digits(f'{AMOUNT_MAX:,}')} تومان باشد"
TRACKING_INVALID = f"شمارهٔ پیگیری باید {to_fa_digits(TRACKING_MIN)} تا {to_fa_digits(TRACKING_MAX)} رقم یا حرف انگلیسی باشد"
CARD_INVALID = "چهار رقم آخر کارت مقصد را درست وارد کنید"
DATE_INVALID = "تاریخ واریز را مثل ۱۴۰۵/۰۹/۲۵ وارد کنید"
DATE_FUTURE = "تاریخ واریز نمی‌تواند بعد از امروز باشد"
DATE_TOO_OLD = "تاریخ واریز خیلی قدیمی است"

_LETTERS = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " ", "\u200f": "", "\u200e": "", "\u202a": "", "\u202b": "", "\u202c": ""})
_GAP = r"[^\n0-9]{0,24}?"
_AMOUNT = re.compile(rf"(?:مبلغ|واریز|انتقال){_GAP}([0-9][0-9,٬.]*[0-9]|[0-9])\s*\+?\s*(ریال|تومان|تومن)?")
_TRACKING = re.compile(
    r"(?:(?:شماره|کد|ش)\s*\.?\s*)?(پیگیری|رهگیری|ارجاع|مرجع)\s*(?:تراکنش)?\s*[:：\-]?\s*\n?\s*([0-9A-Za-z]{4,40})\b"
)
_TO_CARD = re.compile(r"(?:به\s*کارت|کارت\s*مقصد|مقصد)[^\n0-9*]{0,16}([0-9*xX•\- ]{4,30})")
_DATE = re.compile(r"(?<![0-9])((?:1[34]|20)[0-9]{2})\s*[/\-.]\s*([0-9]{1,2})\s*[/\-.]\s*([0-9]{1,2})(?![0-9])")
# A sum of money in any wording a person or a bank uses, also where its unit or exact value stays unknown.
_LABELLED_MONEY = re.compile(rf"(?:مبلغ|واریز|انتقال|برداشت|کارت\s*به\s*کارت){_GAP}[0-9][0-9,٬.]{{3,}}")
_SPOKEN_MONEY = re.compile(r"[0-9][0-9,٬.]*\s*(?:هزار|میلیون)?\s*(?:ریال|تومان|تومن)")
_PREFERRED_TRACKING = ("پیگیری", "رهگیری", "ارجاع", "مرجع")


@dataclass(frozen=True, slots=True)
class DepositFacts:
    amount: int | None = None
    tracking_number: str | None = None
    card_last4: str | None = None
    paid_on: date | None = None

    @property
    def is_empty(self) -> bool:
        return not (self.amount or self.tracking_number or self.card_last4 or self.paid_on)


def today() -> date:
    return datetime.now(DISPLAY_ZONE).date()


def paid_on_text(paid_on: date | None) -> str:
    """The date as staff read and type it, in the displayed calendar; empty when unknown."""
    if paid_on is None:
        return ""
    return format_date(datetime(paid_on.year, paid_on.month, paid_on.day, 12, tzinfo=DISPLAY_ZONE))


def parse_amount(raw: object) -> int:
    text = normalize_digits(str(raw or ""))
    if not text.isdecimal() or len(text) > 12 or not 1 <= int(text) <= AMOUNT_MAX:
        raise ValueError(AMOUNT_INVALID)
    return int(text)


def parse_tracking(raw: object) -> str | None:
    """The number as stored: ASCII, upper case, without spaces and dashes; None when empty."""
    text = normalize_digits(str(raw or "")).replace("-", "").upper()
    if not text:
        return None
    if not (text.isascii() and text.isalnum() and TRACKING_MIN <= len(text) <= TRACKING_MAX):
        raise ValueError(TRACKING_INVALID)
    return text


def parse_card_last4(raw: object) -> str | None:
    """The last four digits; a whole card number is cut to them, so it is never stored."""
    text = normalize_digits(str(raw or "")).replace("-", "")
    if not text:
        return None
    if not (text.isascii() and text.isdecimal() and len(text) in (4, 16)):
        raise ValueError(CARD_INVALID)
    return text[-4:]


def jalali_to_date(year: int, month: int, day: int) -> date:
    """The Gregorian date of a Jalali one; ``ValueError`` when there is no such day."""
    if year not in JALALI_YEARS or not 1 <= month <= 12 or not 1 <= day <= 31:
        raise ValueError(DATE_INVALID)
    # Nowruz is on 20 or 21 March, so the day is within two days of this guess.
    past = (month - 1) * 31 if month <= 7 else 186 + (month - 7) * 30
    guess = date(year + 621, 3, 21) + timedelta(days=past + day - 1)
    for shift in (0, -1, 1, -2, 2):
        found = guess + timedelta(days=shift)
        if gregorian_to_jalali(found.year, found.month, found.day) == (year, month, day):
            return found
    raise ValueError(DATE_INVALID)


def parse_paid_on(raw: object) -> date | None:
    """A Jalali (1405/09/25) or Gregorian (2026-12-16) date that is not in the future; None when empty."""
    text = normalize_digits(str(raw or ""))
    if not text:
        return None
    match = _DATE.fullmatch(text)
    if match is None:
        raise ValueError(DATE_INVALID)
    year, month, day = (int(part) for part in match.groups())
    if year < 1900:
        found = jalali_to_date(year, month, day)
    else:
        try:
            found = date(year, month, day)
        except ValueError:
            raise ValueError(DATE_INVALID) from None
    if found > today():
        raise ValueError(DATE_FUTURE)
    if (today() - found).days > OLDEST_DAYS:
        raise ValueError(DATE_TOO_OLD)
    return found


def _amount_in(text: str) -> int | None:
    """The labelled amount in toman. Without a unit it stays empty: rial or toman would be a guess."""
    found: set[int] = set()
    for number, unit in _AMOUNT.findall(text):
        digits = re.sub(r"[,٬.]", "", number)
        if not unit or not digits:
            continue
        value = int(digits)
        if unit == "ریال":
            if value % RIAL_PER_TOMAN:
                continue
            value //= RIAL_PER_TOMAN
        if 1 <= value <= AMOUNT_MAX:
            found.add(value)
    return found.pop() if len(found) == 1 else None


def _tracking_in(text: str) -> str | None:
    by_label: dict[str, str] = {}
    for label, value in _TRACKING.findall(text):
        if any(char.isdigit() for char in value):
            by_label.setdefault(label, value.upper())
    return next((by_label[label] for label in _PREFERRED_TRACKING if label in by_label), None)


def _card_in(text: str) -> str | None:
    match = _TO_CARD.search(text)
    if match is None:
        return None
    tail = re.sub(r"[^0-9]", "", match.group(1))[-4:]
    return tail if len(tail) == 4 else None


def _date_in(text: str) -> date | None:
    for match in _DATE.finditer(text):
        try:
            return parse_paid_on("/".join(match.groups()))
        except ValueError:
            continue
    return None


def _readable(raw: str | None) -> str:
    """The text with one spelling per letter and ASCII digits."""
    text = str(raw or "")[:TEXT_MAX].translate(_LETTERS)
    # Character by character: ``normalize_digits`` also drops the spaces and separators that keep the fields apart.
    return "".join(normalize_digits(char) or char for char in text)


def names_a_deposit(raw: str | None) -> bool:
    """Whether the text speaks of a payment at all: a sum of money or a tracking number, and not in a question."""
    text = _readable(raw)
    if _tracking_in(text) is not None or _LABELLED_MONEY.search(text):
        return True
    return _SPOKEN_MONEY.search(text) is not None and not any(mark in text for mark in "?؟")


def read_deposit_text(raw: str | None) -> DepositFacts:
    """What a pasted receipt or bank SMS says; every field may be empty."""
    text = _readable(raw)
    return DepositFacts(
        amount=_amount_in(text), tracking_number=_tracking_in(text), card_last4=_card_in(text), paid_on=_date_in(text)
    )
