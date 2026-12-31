"""Features whose background work costs the server noticeably more than the rest.

The settings pages tag these switches «پر مصرف» and say in one line what runs in the
background while they are on, so an owner on a small server knows what to turn off first.
The texts describe the background work in this codebase; keep them in step with the jobs
they name (``app/jobs/scheduler.py``) when an interval or a fan-out changes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.services.first_connect import CHECK_INTERVAL_MINUTES as FIRST_CONNECT_CHECK_MINUTES
from app.services.first_use_nudge import CHECK_INTERVAL_MINUTES as FIRST_USE_CHECK_MINUTES
from app.services.job_metrics import JobStatsView
from app.services.numbers import to_fa_digits
from app.services.usage_alerts import ALERT_CHECK_INTERVAL_HOURS

HEAVY_LABEL = "پر مصرف"

# Settings key -> what runs in the background while the switch is on.
HEAVY_SETTINGS: dict[str, str] = {
    "user_alert_low_enabled": (
        f"هر {to_fa_digits(ALERT_CHECK_INTERVAL_HOURS)} ساعت همهٔ سرویس‌های فعال از پاسارگارد خوانده می‌شوند."
    ),
    "first_use_nudge_enabled": (
        f"هر {to_fa_digits(FIRST_USE_CHECK_MINUTES)} دقیقه سرویس‌های تازه از پاسارگارد خوانده می‌شوند."
    ),
    "first_connect_notice_enabled": (
        f"هر {to_fa_digits(FIRST_CONNECT_CHECK_MINUTES)} دقیقه سرویس‌های منتظر اتصال از پاسارگارد خوانده می‌شوند."
    ),
}

# Connection monitoring has its own page and switch, not a settings key.
CONNECTION_MONITOR_COST = (
    "پردازنده و رم زیادی می‌گیرد. با «فاصلهٔ بررسی» بیشتر، سبک‌تر می‌شود."
)


def heavy_setting_note(key: str) -> str:
    """The background cost of a setting, or an empty string when it is not tagged."""
    return HEAVY_SETTINGS.get(key, "")


# Persian names of the scheduled jobs (ids from app/jobs/scheduler.py) for the resource view.
JOB_LABELS: dict[str, str] = {
    "representative_families": "نمایندگان و زیرمجموعه‌ها",
    "representative_roles": "نقش زیرمجموعه‌ها در پاسارگارد",
    "billing_tick": "صورت‌حساب مصرفی نماینده‌ها",
    "payg_rate_notices": "خبر تغییر قیمت مصرفی",
    "credit_cycle": "دورهٔ اعتبار نماینده‌ها",
    "cashback_mature": "آزادسازی کش‌بک",
    "referral_reward_mature": "واریز پاداش درصدی معرف",
    "reward_grants": "آزادسازی و انقضای هدیه‌های حجم و روز",
    "coupon_win_back": "کوپن بازگشت مشتری",
    "pg_admin_subscription": "اشتراک ادمین‌های پنل",
    "order_purge": "پاکسازی سفارش‌های قدیمی",
    "pending_order_expiry": "لغو خودکار خرید نیمه‌تمام",
    "unpaid_order_reminder": "یادآوری خرید پرداخت‌نشده",
    "scheduled_receipt_approval": "تأیید زمان‌دار رسید",
    "crypto_rate_refresh": "نرخ رمزارز",
    "scheduled_backup": "بکاپ زمان‌بندی‌شده",
    "connection_status": "تست اتصال سرویس",
    "pg_link_watchdog": "پایش ارتباط با پنل",
    "pg_node_alerts": "اعلان قطع نودهای پنل",
    "bbc_settlement_poll": "پیگیری پرداخت «بزن به کارت»",
    "cardpay_settlement_poll": "پیگیری پرداخت CardPay",
    "psp_settlement_poll": "پیگیری پرداخت درگاه",
    "paid_order_recovery": "بازیابی سفارش پرداخت‌شده",
    "volume_external_sync": "شمارش حجم کاربران پنل",
    "chat_message_purge": "پاکسازی پیام‌های گفتگو",
    "bot_state_purge": "پاک‌سازی گفتگوهای نیمه‌کارهٔ قدیمی",
    "service_cleanup": "پاکسازی سرویس‌ها",
    "switch_reverts": "برگشت سوییچ‌های زمان‌دار",
    "admin_subscription_cleanup": "پاکسازی اشتراک ادمین‌های حذف‌شده",
    "account_holds": "غیرفعال‌سازی و فعال‌سازی حساب‌ها",
    "service_holds": "غیرفعال‌سازی و فعال‌سازی تک‌سرویس‌ها",
    "bot_profile_photo": "عکس پروفایل ربات",
    "user_photo_prune": "پاکسازی عکس کاربران",
    "cancellation_notifications": "اعلان لغو سرویس",
    "customer_notices": "اعلان‌های مشتری",
    "outage_alerts": "هشدار و بستن گزارش‌های قطعی",
    "panel_alert_notifications": "هشدارهای پنل",
    "ticket_reminders": "یادآوری تیکت‌های بی‌پاسخ",
    "ticket_auto_close": "بستن خودکار تیکت‌های بی‌پاسخ مشتری",
    "targeted_campaigns": "کمپین‌ها",
    "broadcast": "ارسال همگانی",
    "channel_posts": "پست‌های زمان‌بندی‌شدهٔ کانال",
    "first_use_nudge": "پیام سرویس بدون مصرف",
    "first_connect": "تبریک اولین اتصال",
    "service_activity": "به‌روزرسانی اتصال و مصرف سرویس‌ها",
    "panel_link_names": "به‌روزرسانی نام گروه‌های پاسارگارد",
    "ssl_renewal": "تمدید خودکار گواهی SSL پنل",
    "service_automation": "تمدید و افزایش خودکار",
    "service_reservations": "فعال‌سازی و برگشت رزرو پلن",
    "service_freezes": "پایان توقف سرویس‌ها",
    "reward_followups": "تکمیل پاداش و برگشت ناتمام",
    "service_transfers": "تغییر لینک سرویس‌های منتقل‌شده",
    "service_link_resets": "پیگیری تغییر لینک مشتری",
    "shop_handover": "انتقال کاربران نمایندهٔ منتقل‌شده",
    "shop_connect": "وصل‌کردن ربات نمایندهٔ منتقل‌شده",
    "restore_review": "مقایسهٔ ربات و پنل بعد از ریستور",
    "shop_closing": "ادامهٔ حذف نیمه‌کارهٔ نمایندگی",
    "expiry": "هشدار کمبود حجم و زمان",
    "admin_daily_report": "گزارش روزانه",
    "webhook_watch": "بررسی دریافت پیام تلگرام",
    "start_watch": "خبر استارت کاربر منتظر",
    "stale_receipts": "بستن رسیدهای سفارش‌های بسته‌شده",
    "verifier_handoff": "ارسال رسیدهای بی‌پاسخ به ادمین",
    "pg_bulk_changes": "تغییر گروهی کاربران پاسارگارد",
}

# Jobs behind the switches tagged above, plus the panel recount of capacity-gated shops.
HEAVY_JOBS = frozenset({"connection_status", "expiry", "first_use_nudge", "first_connect", "volume_external_sync"})

RESOURCE_VIEW_LIMIT = 10


@dataclass(frozen=True, slots=True)
class JobUsageRow:
    job_id: str
    label: str
    runs: int
    average_ms: int
    max_ms: int
    failures: int
    overlaps: int
    is_heavy: bool


def job_usage_rows(stats: Sequence[JobStatsView], *, limit: int = RESOURCE_VIEW_LIMIT) -> list[JobUsageRow]:
    """The busiest jobs first (``stats`` is already ordered by total busy time), named in Persian."""
    return [
        JobUsageRow(
            job_id=view.job_id,
            label=JOB_LABELS.get(view.job_id, view.job_id),
            runs=view.runs,
            average_ms=round(view.average_seconds * 1000),
            max_ms=round(view.max_seconds * 1000),
            failures=view.failures,
            overlaps=view.overlaps,
            is_heavy=view.job_id in HEAVY_JOBS,
        )
        for view in stats[:limit]
    ]
