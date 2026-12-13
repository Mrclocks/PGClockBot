"""Support ticket rules each desk (the platform or a shop) sets for its customers.

``users`` reads these to build the settings tabs, so this module imports nothing from the app but the
leaf digit formatter.
Every value is read through ``ticket_rules``, which falls back to the default for anything that
is not a whole number in range, so a broken stored value can never lift a limit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.services.numbers import to_fa_digits

ENABLED_KEY = "tickets_enabled"
OPEN_LIMIT_KEY = "ticket_open_limit"
RATE_LIMIT_KEY = "ticket_message_rate_limit"
RATE_MINUTES_KEY = "ticket_message_rate_minutes"
BODY_MAX_KEY = "ticket_body_max"
REOPEN_DAYS_KEY = "ticket_reopen_days"
AUTO_CLOSE_DAYS_KEY = "ticket_auto_close_days"
ATTACHMENTS_KEY = "ticket_attachments_enabled"
ATTACHMENT_MB_KEY = "ticket_attachment_max_mb"

TAB_KEY = "ticket_rules"
GROUP_TITLE = "قوانین تیکت"
# A subject is a short title shown in ticket lists and on buttons; the details go in the message.
SUBJECT_MAX = 30
SUBJECT_HINT = f"کوتاه بنویسید، حداکثر {to_fa_digits(SUBJECT_MAX)} حرف؛ توضیح کامل را در متن پیام بنویسید."
SUBJECT_TOO_LONG = f"موضوع طولانی است؛ کوتاه‌تر بنویسید (حداکثر {to_fa_digits(SUBJECT_MAX)} حرف)."
TICKETS_CLOSED_TEXT = "ثبت تیکت تازه فعلاً بسته است؛ از راه‌های ارتباطی پشتیبانی استفاده کنید."

TICKET_RULE_DEFAULTS: dict[str, str] = {
    ENABLED_KEY: "1",
    OPEN_LIMIT_KEY: "5",
    RATE_LIMIT_KEY: "10",
    RATE_MINUTES_KEY: "10",
    BODY_MAX_KEY: "2000",
    REOPEN_DAYS_KEY: "0",
    AUTO_CLOSE_DAYS_KEY: "0",
    ATTACHMENTS_KEY: "1",
    ATTACHMENT_MB_KEY: "5",
}
TICKET_RULE_BOUNDS: dict[str, tuple[int, int]] = {
    OPEN_LIMIT_KEY: (1, 50),
    RATE_LIMIT_KEY: (1, 100),
    RATE_MINUTES_KEY: (1, 1440),
    # Telegram's message limit is 4096 characters; the staff alert adds a header.
    BODY_MAX_KEY: (100, 3500),
    REOPEN_DAYS_KEY: (0, 90),
    AUTO_CLOSE_DAYS_KEY: (0, 60),
    # Telegram lets a bot download files up to 20 MB.
    ATTACHMENT_MB_KEY: (1, 20),
}

WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (ENABLED_KEY, "ثبت تیکت تازه", "toggle",
     "خاموش: دکمهٔ «تیکت جدید» در ربات و مینی‌اپ پنهان می‌شود؛ تیکت‌های باز همچنان پاسخ می‌گیرند."),
    (OPEN_LIMIT_KEY, "سقف تیکت باز هر مشتری", "number",
     "مشتری بیش از این تعداد تیکت بازنشده نمی‌تواند داشته باشد. از ۱ تا ۵۰."),
    (RATE_LIMIT_KEY, "سقف پیام", "number",
     "بیشترین تعداد پیام یک مشتری در بازهٔ زیر، روی همهٔ تیکت‌هایش. از ۱ تا ۱۰۰."),
    (RATE_MINUTES_KEY, "بازهٔ سقف پیام (دقیقه)", "number", "از ۱ تا ۱۴۴۰ دقیقه."),
    (BODY_MAX_KEY, "حداکثر طول پیام (حرف)", "number", "از ۱۰۰ تا ۳۵۰۰ حرف."),
    (REOPEN_DAYS_KEY, "بازگشایی تیکت بسته (روز)", "number",
     "اگر مشتری تا این چند روز بعد از بسته شدن پاسخ دهد، همان تیکت دوباره باز می‌شود. ۰ = خاموش."),
    (AUTO_CLOSE_DAYS_KEY, "بستن خودکار تیکت پاسخ‌داده (روز)", "number",
     "تیکتی که پشتیبانی جواب داده و مشتری این چند روز پاسخی نداده، خودکار بسته می‌شود و به مشتری خبر داده می‌شود. ۰ = خاموش."),
    (ATTACHMENTS_KEY, "پیوست مشتری", "toggle",
     "مشتری در ربات عکس، PDF یا فایل متنی می‌فرستد؛ پشتیبان در ربات می‌گیرد و در وب پنل فقط دانلود می‌کند."),
    (ATTACHMENT_MB_KEY, "حداکثر حجم پیوست (مگابایت)", "number", "از ۱ تا ۲۰ مگابایت."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


@dataclass(frozen=True, slots=True)
class TicketRules:
    accepts_new: bool
    open_limit: int
    rate_limit: int
    rate_window: timedelta
    body_max: int
    reopen_window: timedelta | None
    attachments: bool = True
    attachment_max_bytes: int = 5 * 1024 * 1024

    @property
    def reopens(self) -> bool:
        return self.reopen_window is not None


def _bounded(ui: Mapping[str, Any], key: str) -> int:
    low, high = TICKET_RULE_BOUNDS[key]
    raw = str(ui.get(key, "")).strip()
    if raw.isascii() and raw.isdigit() and low <= int(raw) <= high:
        return int(raw)
    return int(TICKET_RULE_DEFAULTS[key])


def auto_close_days(raw: object) -> int:
    """The configured days, 0 (off) for anything that is not a whole number in range."""
    return _bounded({AUTO_CLOSE_DAYS_KEY: raw}, AUTO_CLOSE_DAYS_KEY)


def ticket_rules(ui: Mapping[str, Any]) -> TicketRules:
    """The desk's rules from its settings; unknown or out-of-range values read as the default."""
    reopen_days = _bounded(ui, REOPEN_DAYS_KEY)
    return TicketRules(
        accepts_new=str(ui.get(ENABLED_KEY, TICKET_RULE_DEFAULTS[ENABLED_KEY])).strip() != "0",
        open_limit=_bounded(ui, OPEN_LIMIT_KEY),
        rate_limit=_bounded(ui, RATE_LIMIT_KEY),
        rate_window=timedelta(minutes=_bounded(ui, RATE_MINUTES_KEY)),
        body_max=_bounded(ui, BODY_MAX_KEY),
        reopen_window=timedelta(days=reopen_days) if reopen_days else None,
        attachments=str(ui.get(ATTACHMENTS_KEY, TICKET_RULE_DEFAULTS[ATTACHMENTS_KEY])).strip() != "0",
        attachment_max_bytes=_bounded(ui, ATTACHMENT_MB_KEY) * 1024 * 1024,
    )


DEFAULT_RULES = ticket_rules({})
