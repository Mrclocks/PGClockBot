"""What the «پروکسی خروجی» settings page shows: each route's mode and the health of its real traffic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.services.numbers import to_fa_digits
from app.services.outbound_proxy import ProxyRoute, RouteStatus, all_route_statuses
from app.services.system_health import ERR, NEUTRAL, OK, WARN, HealthItem

ROUTE_LABELS: dict[ProxyRoute, str] = {
    ProxyRoute.TELEGRAM: "تلگرام",
    ProxyRoute.PANEL: "پنل پاسارگارد",
    ProxyRoute.PAYMENT: "درگاه‌های پرداخت",
    ProxyRoute.AI: "دستیار هوشمند",
}
ROUTE_HELP: dict[ProxyRoute, str] = {
    ProxyRoute.TELEGRAM: "ربات اصلی، ربات فروشگاه‌ها و ربات‌های اعلان؛ برای سروری که به تلگرام دسترسی ندارد",
    ProxyRoute.PANEL: "همهٔ درخواست‌های ربات و وب‌پنل به پاسارگارد",
    ProxyRoute.PAYMENT: "همهٔ درگاه‌ها؛ معمولاً برای سرور خارج که درگاه ایرانی آن را نمی‌پذیرد",
    ProxyRoute.AI: "سرویس‌های هوش مصنوعی؛ برای سروری که به Claude، GPT یا Gemini دسترسی ندارد",
}
ROUTE_ICONS: dict[ProxyRoute, str] = {
    ProxyRoute.TELEGRAM: "telegram",
    ProxyRoute.PANEL: "server",
    ProxyRoute.PAYMENT: "wallet",
    ProxyRoute.AI: "spark",
}


@dataclass(frozen=True, slots=True)
class RouteForm:
    """One route as the form shows it; the saved address is only ever shown masked."""

    key: str
    label: str
    help: str
    enabled: bool
    masked_address: str
    status: HealthItem


def _ago(moment: datetime, now: datetime) -> str:
    minutes = int((now - moment).total_seconds() // 60)
    if minutes < 1:
        return "همین الان"
    if minutes < 60:
        return f"{to_fa_digits(minutes)} دقیقه پیش"
    return f"{to_fa_digits(minutes // 60)} ساعت پیش"


def _way(status: RouteStatus) -> str:
    if status.mode == "proxy":
        return "از پروکسی"
    if status.mode == "invalid":
        return status.invalid_reason or "آدرس ذخیره‌شده نامعتبر است؛ مستقیم وصل می‌شود"
    return "مستقیم"


def _tone_and_detail(status: RouteStatus, now: datetime) -> tuple[str, str]:
    if status.mode == "invalid":
        return WARN, ""
    if status.is_failing and status.last_error_at is not None:
        return ERR, f"اتصال ناموفق، {_ago(status.last_error_at, now)}"
    if status.last_ok_at is not None:
        return OK, f"آخرین اتصال موفق {_ago(status.last_ok_at, now)}"
    return NEUTRAL, "هنوز اتصالی از این مسیر نبوده"


def route_health_item(status: RouteStatus, now: datetime) -> HealthItem:
    tone, detail = _tone_and_detail(status, now)
    summary = " · ".join(part for part in (_way(status), detail) if part)
    return HealthItem(status.route.value, ROUTE_LABELS[status.route], ROUTE_ICONS[status.route], tone, summary)


def route_forms(now: datetime | None = None) -> tuple[RouteForm, ...]:
    moment = now or datetime.now(timezone.utc)
    return tuple(
        RouteForm(
            key=status.route.value,
            label=ROUTE_LABELS[status.route],
            help=ROUTE_HELP[status.route],
            enabled=status.mode == "proxy",
            masked_address=status.proxy_display,
            status=route_health_item(status, moment),
        )
        for status in all_route_statuses()
    )
