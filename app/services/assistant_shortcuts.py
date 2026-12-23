"""Common requests that need no AI: a known phrase goes straight to its tool and answers at once.

Only a whole message that means exactly one thing is taken; anything with a word more goes to the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.list_query import fold_search_text

# Words that carry no meaning in a short request: «لیست پلن‌های منو بیار» is «پلن».
_FILLERS = frozenset(
    "لیست فهرست رو را بده بیار بیاور نشون نشان نمایش کن لطفا من منو ام مو همه ی ها های هایی هام هامو هایم چند تا چندتا چندتاس "
    "چندتاست چندتان تعداد دارم داریم است هست هستن هستند هستم چیه چیست چقدر چقدره بود بوده شده شدن گزارش آمار".split()
)
_ENDINGS = re.compile(r"(?:هایی|هامو|هام|های|ها)$")
_NOT_WORDS = re.compile(r"[^\w\s]")


@dataclass(frozen=True, slots=True)
class Shortcut:
    """The tool a phrase stands for; ``for_customer`` ones need the customer the person is looking at."""

    tool: str
    arguments: dict[str, str | int] = field(default_factory=dict)
    for_customer: bool = False


_PHRASES: tuple[tuple[Shortcut, tuple[str, ...]], ...] = (
    (Shortcut("find_plans"), ("پلن", "تعرفه", "قیمت پلن", "پلن فروش")),
    (Shortcut("find_plans", {"state": "active"}), ("پلن فعال",)),
    (Shortcut("find_plans", {"state": "inactive"}), ("پلن خاموش", "پلن غیرفعال", "پلن غیر فعال")),
    (Shortcut("find_services", {"state": "expiring"}),
     ("سرویس رو به پایان", "سرویس نزدیک انقضا", "سرویس در حال انقضا", "سرویس در حال اتمام")),
    (Shortcut("find_services", {"state": "volume_low"}), ("سرویس کم حجم", "سرویس کم‌حجم", "سرویس حجم رو به پایان")),
    (Shortcut("find_services", {"state": "expired"}), ("سرویس منقضی", "سرویس تمام")),
    (Shortcut("find_services", {"state": "active"}), ("سرویس فعال",)),
    (Shortcut("sales_report", {"period": "day"}), ("فروش امروز", "امروز فروش")),
    (Shortcut("sales_report", {"period": "week"}), ("فروش این هفته", "فروش هفته", "فروش هفتگی", "فروش هفت روز اخیر")),
    (Shortcut("sales_report", {"period": "month"}), ("فروش این ماه", "فروش ماه", "فروش ماهانه", "فروش ۳۰ روز اخیر")),
    (Shortcut("find_orders", {"status": "delivered", "period": "yesterday"}), ("فروش دیروز",)),
    (Shortcut("find_payments", {"status": "pending"}),
     ("رسید منتظر", "رسید منتظر تایید", "رسید منتظر تأیید", "رسید در انتظار", "رسید در انتظار تایید", "رسید تایید نشده")),
    (Shortcut("find_tickets", {"status": "waiting"}),
     ("تیکت منتظر", "تیکت منتظر جواب", "تیکت بی جواب", "تیکت بی پاسخ", "تیکت باز", "تیکت جواب نداده")),
    (Shortcut("find_customers", {"state": "blocked"}), ("مشتری مسدود", "کاربر مسدود", "کاربران مسدود", "مشتریان مسدود")),
    (Shortcut("find_customers", {"state": "no_service"}), ("مشتری بدون سرویس", "کاربر بدون سرویس", "مشتریان بدون سرویس")),
    (Shortcut("panel_status"),
     ("کاربران پاسارگارد", "کاربر پاسارگارد", "وضعیت پاسارگارد", "پاسارگارد", "وضعیت نود", "نود")),
    (Shortcut("find_resellers"), ("نماینده", "نمایندگان")),
    (Shortcut("top_sellers", {"by": "plan", "period": "month"}), ("پرفروش ترین پلن", "پرفروش‌ترین پلن", "پلن پرفروش")),
    (Shortcut("top_sellers", {"by": "customer", "period": "month"}), ("بهترین مشتری", "بهترین مشتریان", "مشتری برتر")),
    (Shortcut("find_settings", {"state": "on"}), ("تنظیم روشن", "تنظیمات روشن", "گزینه روشن")),
    (Shortcut("customer_details", for_customer=True), ("سرویس این مشتری", "سرویس این کاربر", "مشخصات این مشتری")),
    (Shortcut("find_orders", for_customer=True), ("سفارش این مشتری", "سفارش این کاربر")),
    (Shortcut("find_payments", for_customer=True), ("پرداخت این مشتری", "پرداخت این کاربر")),
)


def bare_phrase(text: str) -> str:
    """The request without fillers, plural endings, punctuation and spaces, so one meaning has one form."""
    words = _NOT_WORDS.sub(" ", fold_search_text(text)).split()
    kept = [_ENDINGS.sub("", word) for word in words if word not in _FILLERS]
    return "".join(word for word in kept if word and word not in _FILLERS)


_BY_PHRASE: dict[str, Shortcut] = {bare_phrase(phrase): shortcut for shortcut, phrases in _PHRASES for phrase in phrases}


def find_shortcut(text: str) -> Shortcut | None:
    return _BY_PHRASE.get(bare_phrase(text))
