"""Settings, states and fixed texts of the service reservation, without the service's own imports.

``users`` reads these to build the settings tabs, so this module imports only ``plan_scope``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.plan_scope import ALL, PlanScope, parse_plan_scope

ENABLED_KEY = "service_reservation_enabled"
PLANS_KEY = "service_reservation_plans"
OTHER_CATEGORY_KEY = "service_reservation_other_category"
AHEAD_HOURS_KEY = "service_reservation_ahead_hours"
REMINDER_HOURS_KEY = "service_reservation_reminder_hours"
# Off until a person turns it on; once on, every plan and every category may be reserved.
RESERVATION_DEFAULTS = {
    ENABLED_KEY: "0",
    PLANS_KEY: ALL,
    OTHER_CATEGORY_KEY: "1",
    AHEAD_HOURS_KEY: "0",
    REMINDER_HOURS_KEY: "24",
}
RESERVATION_BOUNDS = {AHEAD_HOURS_KEY: (0, 72), REMINDER_HOURS_KEY: (0, 168)}

STATUS_RESERVED = "reserved"
STATUS_ACTIVATING = "activating"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
OPEN_STATUSES = (STATUS_RESERVED, STATUS_ACTIVATING)
STATUS_LABELS = {
    STATUS_RESERVED: "در انتظار فعال‌سازی",
    STATUS_ACTIVATING: "در حال فعال‌سازی",
    STATUS_DONE: "فعال شد",
    STATUS_FAILED: "ناموفق، طبق روال سفارش ناموفق تعیین تکلیف شد",
    STATUS_CANCELLED: "لغو و برگشت به کیف پول",
}
# Why a reservation was closed without being applied (``closed_reason``).
CLOSED_BY_CUSTOMER = "customer"
CLOSED_BY_STAFF = "staff"
CLOSED_SERVICE_GONE = "service_gone"
CLOSED_OWNER_CHANGED = "owner_changed"
CLOSED_PLAN_GONE = "plan_gone"
CLOSED_LABELS = {
    CLOSED_BY_CUSTOMER: "لغو به درخواست مشتری",
    CLOSED_BY_STAFF: "لغو توسط پشتیبانی",
    CLOSED_SERVICE_GONE: "سرویس لغو یا حذف شد",
    CLOSED_OWNER_CHANGED: "سرویس به مشتری دیگری منتقل شد",
    CLOSED_PLAN_GONE: "پلن رزروشده حذف شد",
}

# Customer notices (customer_notice_queue); ``reason`` carries the plan name.
NOTICE_RESERVED = "reservation_reserved"
NOTICE_DONE = "reservation_done"
NOTICE_REFUNDED = "reservation_refunded"
NOTICE_REMINDER = "reservation_reminder"
NOTICE_TEXTS = {
    NOTICE_RESERVED: (
        "📌 <b>بسته رزرو شد</b>\nسرویس: <code>{name}</code>\nپلن رزروشده: <b>{detail}</b>\n"
        "با تمام شدن حجم یا زمان سرویس، این پلن خودکار فعال می‌شود. تا پیش از فعال شدن می‌توانید "
        "از کارت سرویس رزرو را لغو کنید و مبلغ به کیف پول برمی‌گردد."
    ),
    NOTICE_DONE: (
        "✅ <b>بستهٔ رزروی فعال شد</b>\nسرویس: <code>{name}</code>\nپلن: <b>{detail}</b>\n"
        "سرویس شما با پلن رزروشده ادامه پیدا کرد."
    ),
    NOTICE_REFUNDED: (
        "↩️ <b>رزرو بسته لغو شد</b>\nسرویس: <code>{name}</code>\n{detail}\n"
        "مبلغ رزرو به کیف پول شما برگشت."
    ),
    NOTICE_REMINDER: (
        "⏰ <b>بستهٔ رزروی به‌زودی فعال می‌شود</b>\nسرویس: <code>{name}</code>\nپلن: <b>{detail}</b>\n"
        "با پایان زمان یا حجم فعلی، این پلن خودکار روی سرویس فعال می‌شود."
    ),
}

GROUP_TITLE = "رزرو بسته"
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (ENABLED_KEY, "رزرو بسته برای بعد از اتمام سرویس", "toggle",
     "مشتری از کارت سرویس یک پلن را رزرو می‌کند و همان لحظه از کیف پول می‌پردازد. با تمام شدن حجم یا زمان، "
     "پلن یک بار خودکار فعال می‌شود. با تمدید خودکار روشن، رزرو ممکن نیست."),
    (PLANS_KEY, "پلن‌های قابل رزرو", "plans",
     "فقط این پلن‌ها رزرو می‌شوند. «همهٔ پلن‌ها» پلن‌هایی را هم که بعداً می‌سازید شامل می‌شود."),
    (OTHER_CATEGORY_KEY, "رزرو از دسته‌های دیگر", "toggle",
     "روشن: مشتری پلن هر دسته‌ای را رزرو می‌کند و سرویس با گروه‌های پلن جدید از نو شروع می‌شود؛ "
     "باقی‌ماندهٔ قبلی منتقل نمی‌شود. خاموش: فقط پلن‌های دستهٔ خود سرویس."),
    (AHEAD_HOURS_KEY, "فعال‌سازی پیش از انقضا (ساعت)", "number",
     "فقط برای پلنی از همان دسته که زمان و حجم باقی‌مانده را منتقل می‌کند؛ بقیه هنگام اتمام فعال می‌شوند. "
     "۰ = هنگام اتمام. حداکثر ۷۲."),
    (REMINDER_HOURS_KEY, "یادآوری پیش از فعال شدن (ساعت)", "number",
     "این‌قدر ساعت پیش از پایان زمان سرویس، به مشتری خبر داده می‌شود که بستهٔ رزروی فعال می‌شود. ۰ = خاموش."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


@dataclass(frozen=True, slots=True)
class ReservationPolicy:
    enabled: bool
    other_category: bool
    ahead_hours: int
    reminder_hours: int
    plans: PlanScope = PlanScope(True, frozenset())

    def allows_plan(self, plan_id: int | None) -> bool:
        return self.enabled and self.plans.allows(plan_id)


def _on(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "on", "yes"}


def _bounded(ui: Mapping[str, Any], key: str) -> int:
    low, high = RESERVATION_BOUNDS[key]
    try:
        value = int(str(ui.get(key, RESERVATION_DEFAULTS[key])).strip())
    except (TypeError, ValueError):
        value = int(RESERVATION_DEFAULTS[key])
    return min(max(value, low), high)


def reservation_policy(ui: Mapping[str, Any]) -> ReservationPolicy:
    return ReservationPolicy(
        enabled=_on(ui.get(ENABLED_KEY, RESERVATION_DEFAULTS[ENABLED_KEY])),
        other_category=_on(ui.get(OTHER_CATEGORY_KEY, RESERVATION_DEFAULTS[OTHER_CATEGORY_KEY])),
        ahead_hours=_bounded(ui, AHEAD_HOURS_KEY),
        reminder_hours=_bounded(ui, REMINDER_HOURS_KEY),
        plans=parse_plan_scope(ui.get(PLANS_KEY, RESERVATION_DEFAULTS[PLANS_KEY])),
    )
