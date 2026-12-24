"""Why a delivery failed, as staff read it in «تحویل ناموفق».

``DeliveryFailure.error`` keeps the exception text: a panel address, an SQL statement, a provider's English answer.
None of it reaches the page. The text is matched against known causes and a fixed sentence is shown instead; what is
not recognised says so. The detail goes to the server log when the failure is recorded.
"""

from __future__ import annotations

import re

from app.db.models import DeliveryFailure
from app.services.link_errors import PASARGUARD_ERRORS, LinkFault
from app.services.redact import redact

UNKNOWN_REASON = "علت مشخص نیست. یک بار دیگر امتحان کنید و اگر ماند، لاگ سرور را ببینید."
BOT_CLOSED = "مشتری ربات را بسته است و پیام تحویل نرسید. بخواهید ربات را باز کند، بعد «ارسال مجدد پیام» را بزنید."
MESSAGE_NOT_SENT = "پیام تحویل به تلگرام نرسید، چون ارتباط با تلگرام قطع شد. «ارسال مجدد پیام» را بزنید."
BOT_TOKEN_REFUSED = "پیام تحویل نرفت، چون تلگرام توکن ربات را رد کرد. توکن ربات را در تنظیمات تازه کنید."
PANEL_USER_GONE = "کاربر، قالب یا گروه این سفارش در پاسارگارد پیدا نشد. پلن و سرویس را در پاسارگارد بررسی کنید."
NAME_TAKEN = "نام کاربری این سرویس در پاسارگارد گرفته شده است. نام تکراری را بررسی کنید، بعد ادامه دهید."
PANEL_REFUSED = "پاسارگارد مشخصات سرویس را نپذیرفت. قالب، گروه و سقف حجم و زمان پلن را بررسی کنید."
NOT_SAVED = "ثبت نتیجه در پنل کامل نشد. در پاسارگارد ببینید سرویس ساخته شده یا نه، بعد ادامه دهید."

# In order: the first pattern that matches names the cause. Telegram comes before the panel because both time out.
_CAUSES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), reason)
    for pattern, reason in (
        (r"bot was (blocked|kicked)|user is deactivated|chat not found|can't initiate conversation", BOT_CLOSED),
        (r"telegram server says\W+unauthorized|telegramunauthorized", BOT_TOKEN_REFUSED),
        (r"telegram|http client says", MESSAGE_NOT_SENT),
        (r"sqlalchemy|asyncpg|psycopg|integrityerror|operationalerror|deadlock", NOT_SAVED),
        (r"\b409\b|already exists|already taken", NAME_TAKEN),
        (r"\b(401|403)\b|unauthorized|forbidden", PASARGUARD_ERRORS[LinkFault.LOGIN]),
        (r"\b404\b|not found|no panel user|plan missing", PANEL_USER_GONE),
        (r"\b(400|422)\b|unprocessable|validation error", PANEL_REFUSED),
        (r"timed?[ -]?out|timeout|deadline exceeded", PASARGUARD_ERRORS[LinkFault.TIMEOUT]),
        (r"name or service not known|temporary failure in name resolution|getaddrinfo", PASARGUARD_ERRORS[LinkFault.ADDRESS]),
        (r"connect\w* (refused|failed|error)|all connection attempts failed|connecterror", PASARGUARD_ERRORS[LinkFault.REFUSED]),
        (r"\b5\d\d\b|bad gateway|service unavailable|internal server", PASARGUARD_ERRORS[LinkFault.SERVER]),
    )
)
_PERSIAN = re.compile(r"[\u0600-\u06FF]")
# Text of ours is plain Persian. A Latin word, a digit run or a link means something was pasted into it.
_FOREIGN = re.compile(r"[A-Za-z]{2,}|\d{3,}|[<>{}@/\\]")
_OWN_TEXT_LIMIT = 160
_ADDRESS = re.compile(r"\w+://\S+|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")


def failure_reason(error: str | None) -> str:
    """A sentence of ours for a stored delivery error; never a part of a panel, database or gateway answer."""
    text = (error or "").strip()
    if _PERSIAN.search(text) and not _FOREIGN.search(text) and len(text) <= _OWN_TEXT_LIMIT:
        return text
    return next((reason for pattern, reason in _CAUSES if pattern.search(text)), UNKNOWN_REASON)


def failure_reasons(failures: list[DeliveryFailure]) -> dict[int, str]:
    """The reason of each listed failure, by failure id."""
    return {int(failure.id): failure_reason(failure.error) for failure in failures}


def loggable_error(error: str | None) -> str:
    """The detail for the server log, without secrets and internal addresses."""
    return _ADDRESS.sub("<address>", redact(error))
