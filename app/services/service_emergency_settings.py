"""Settings of the emergency service, without the service's own imports.

``users`` reads these to build the settings tabs, so this module imports only ``plan_scope``.
Unknown or out-of-range stored values read as the default, so a broken value never widens a limit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.plan_scope import PlanScope, parse_plan_scope

ENABLED_KEY = "service_emergency_enabled"
AUTO_KEY = "service_emergency_auto"
PLANS_KEY = "service_emergency_plans"
GB_KEY = "service_emergency_gb"
HOURS_KEY = "service_emergency_hours"
COOLDOWN_KEY = "service_emergency_cooldown_days"
MIN_ORDERS_KEY = "service_emergency_min_orders"
DAILY_CAP_KEY = "service_emergency_daily_cap"
PRICE_KEY = "service_emergency_price"
# Same ceiling as catalog prices (catalog_pricing.MAX_PRICE), which this module cannot import.
PRICE_MAX = 2_000_000_000
# Owner only: whether shops may turn the emergency service on for their own customers.
SHOPS_KEY = "service_emergency_shops"

EMERGENCY_DEFAULTS: dict[str, str] = {
    ENABLED_KEY: "0", AUTO_KEY: "0", PLANS_KEY: "", GB_KEY: "1", HOURS_KEY: "24", COOLDOWN_KEY: "30",
    MIN_ORDERS_KEY: "1", DAILY_CAP_KEY: "20", SHOPS_KEY: "0", PRICE_KEY: "0",
}
EMERGENCY_BOUNDS: dict[str, tuple[int, int]] = {
    GB_KEY: (1, 20), HOURS_KEY: (1, 72), COOLDOWN_KEY: (1, 365), MIN_ORDERS_KEY: (0, 100), DAILY_CAP_KEY: (1, 1000),
    PRICE_KEY: (0, PRICE_MAX),
}

GROUP_TITLE = "سرویس اضطراری"
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (ENABLED_KEY, "سرویس اضطراری", "toggle",
     "مشتری‌ای که حجم یا زمان سرویسش تمام شده، از «⚙️ بیشتر» همان سرویس کمی حجم و زمان رایگان درخواست می‌کند "
     "تا بتواند تمدید کند."),
    (AUTO_KEY, "تأیید خودکار", "toggle",
     "روشن: درخواستی که شرط‌های زیر را دارد بی‌درنگ اعمال می‌شود. خاموش: هر درخواست منتظر تأیید ادمین می‌ماند."),
    (PLANS_KEY, "پلن‌ها", "plans", "فقط سرویس‌های این پلن‌ها درخواست می‌دهند. پلن تست هیچ‌وقت شامل نمی‌شود."),
    (GB_KEY, "حجم اضطراری (گیگ)", "number", "از ۱ تا ۲۰ گیگ؛ به حجم مصرف‌شدهٔ همان لحظه اضافه می‌شود."),
    (HOURS_KEY, "زمان اضطراری (ساعت)", "number", "از ۱ تا ۷۲ ساعت؛ از همین حالا یا از انقضای فعلی، هر کدام دیرتر."),
    (COOLDOWN_KEY, "فاصلهٔ دو درخواست (روز)", "number", "هر سرویس در این مدت فقط یک بار سرویس اضطراری می‌گیرد."),
    (MIN_ORDERS_KEY, "حداقل خرید موفق مشتری", "number", "مشتری تازه‌ای که کمتر از این تعداد خرید دارد درخواست نمی‌دهد."),
    (DAILY_CAP_KEY, "سقف روزانهٔ فروشگاه", "number", "بیشترین تعداد سرویس اضطراری اعمال‌شده در یک روز."),
    (PRICE_KEY, "هزینه (تومان)", "number",
     "۰ = رایگان. بیشتر از ۰: هنگام تأیید از کیف پول مشتری کم می‌شود؛ اگر کاربر در پنل نباشد برمی‌گردد."),
]
OWNER_FIELDS: list[tuple[str, str, str, str]] = [
    (SHOPS_KEY, "اجازه به فروشگاه‌های نماینده", "toggle",
     "خاموش: سرویس اضطراری فقط در ربات اصلی کار می‌کند، حتی اگر نماینده آن را روشن کرده باشد."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]
OWNER_BOT_FIELDS: list[tuple[str, str, str]] = [
    *BOT_FIELDS, *((key, label, kind) for key, label, kind, _help in OWNER_FIELDS),
]


@dataclass(frozen=True, slots=True)
class EmergencyPolicy:
    enabled: bool
    auto: bool
    gb: int
    hours: int
    cooldown_days: int
    min_orders: int
    daily_cap: int
    price: int = 0
    plans: PlanScope = PlanScope(False, frozenset())

    def allows_plan(self, plan_id: int | None) -> bool:
        return self.enabled and self.plans.allows(plan_id)


def _on(ui: Mapping[str, Any], key: str) -> bool:
    return str(ui.get(key, EMERGENCY_DEFAULTS[key])).strip().lower() in {"1", "true", "on", "yes"}


def _bounded(ui: Mapping[str, Any], key: str) -> int:
    low, high = EMERGENCY_BOUNDS[key]
    raw = str(ui.get(key, "")).strip()
    if raw.isascii() and raw.isdigit() and low <= int(raw) <= high:
        return int(raw)
    return int(EMERGENCY_DEFAULTS[key])


def emergency_policy(ui: Mapping[str, Any], *, shops_allowed: bool = True) -> EmergencyPolicy:
    """The desk's policy; ``shops_allowed`` is the Owner's switch, False turns a shop's policy off."""
    return EmergencyPolicy(
        enabled=_on(ui, ENABLED_KEY) and shops_allowed,
        auto=_on(ui, AUTO_KEY),
        gb=_bounded(ui, GB_KEY),
        hours=_bounded(ui, HOURS_KEY),
        cooldown_days=_bounded(ui, COOLDOWN_KEY),
        min_orders=_bounded(ui, MIN_ORDERS_KEY),
        daily_cap=_bounded(ui, DAILY_CAP_KEY),
        price=_bounded(ui, PRICE_KEY),
        plans=parse_plan_scope(ui.get(PLANS_KEY)),
    )
